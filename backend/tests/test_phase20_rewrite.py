"""Phase 20 tests (2026-11-30): Mode R rewrites.

* T20.1 — rewrite validation: a clean rewrite passes; a verbatim
  source sentence, an invented quote, a banned phrase, a source
  mention, and an opening paragraph without the title's key terms
  each fail.
* T20.2 — title keywords + person/topic names: keywords come from
  the title; names are capitalised sequences, stop-listed.
* T20.3 — Commons licences: public domain ranks first, CC-BY/SA
  commercial-use ranks second, NC/ND/fair-use are refused.
* T20.4 — Commons event relevance: a photo from the same event
  window whose caption mentions the event passes; a years-old photo
  of the same person fails; without a date the caption must carry
  at least two key terms.
* T20.5 — providers: GitHub Models parses a 200 reply, reports a
  429 as retryable, and refuses without a token; Pollinations text
  parses a 200 reply and reports a 402 as retryable.
* T20.6 — image chain: Commons photo first, Openverse real photo
  second, feed image third, no image at all leaves the job
  image-pending; stored images are measured and JPEG. No AI
  illustrations anywhere (owner order 2026-12-01).
* T20.7 — worker queue: fresh first, newest-only (an article older
  than the cutoff is skipped, never backfilled), a failing
  extraction never fails the step, an image-less job parks as
  image_pending with its text stored.
* T20.8 — newsroom: a Mode R story carries no origin/source key,
  one newsroom author, a raw-host image URL; verify_newsroom flags
  a source mention in a shipped story; build_live_newsroom keeps
  Mode R (its image needs no deploy).
* T20.9 — migration 0009 applies on a scratch DB and the rewrite
  step is wired into run_cycle (summary carries rewritten).
* T20.10 — collect workflow grants `models: read` and dispatches a
  deploy when a cycle rewrote >= 1 article.
"""

from __future__ import annotations

import io
import json
import urllib.error
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import yaml
from PIL import Image

from backend.app import migrate as migrate_mod
from backend.app.config import load_settings
from backend.app.database import get_engine, get_session
from backend.app.models import Article, Source
from backend.app.services import rewrite_worker as worker_mod
from backend.app.services.commons_images import (
    CommonsPhoto,
    find_event_photo,
    is_event_relevant,
    licence_rank,
)
from backend.app.services.rewrite import (
    build_prompt,
    find_source_mentions,
    person_topic_names,
    split_rewrite,
    title_keywords,
    validate_rewrite,
)
from backend.app.services.rewrite_images import fetch_rewrite_image
from backend.app.services.rewrite_providers import (
    GitHubModelsProvider,
    PollinationsTextProvider,
    ProviderResult,
)
from backend.app.sitegen.newsroom import (
    NEWSROOM_AUTHOR_KEY,
    build_live_newsroom,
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
    "Why it matters\n\n"
    "The prime minister welcomed the outcome as a call for steady "
    "government and pledged to put a cabinet together without delay, "
    "while rival parties questioned tallies in a handful of areas "
    "and signalled they may take their complaints to the courts.\n\n"
    "What happens next\n\n"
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


def _words(text: str) -> int:
    return len(text.split())


def _jpeg_bytes(width: int = 1280, height: int = 720) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (width, height), (20, 40, 90)).save(buf, "JPEG")
    return buf.getvalue()


# --- T20.1 / T20.2: validation, keywords, names --------------------------


def test_valid_rewrite_passes():
    assert _words(GOOD_REWRITE) >= 200
    assert validate_rewrite(
        title=TITLE, source_text=SOURCE_TEXT, rewrite=GOOD_REWRITE) == []


# --- Added-value structure (owner order 2026-12-20) ---------------------


def test_build_prompt_requires_added_value_structure():
    for tier, subheads in (("short", "2 short subheadings"),
                           ("standard", "2-3 short subheadings"),
                           ("long", "3-4 short subheadings")):
        prompt = build_prompt(TITLE, SOURCE_TEXT,
                              ["spain", "election"], tier=tier)
        # Tier totals still fit: the two required headings count
        # within the tier's subhead total.
        assert subheads in prompt, tier
        assert "count within that subheading total" in prompt
        # What happened -> why it matters -> what happens next,
        # in that order, headings exact.
        assert "what happened" in prompt
        assert "exactly 'Why it matters'" in prompt
        assert "exactly 'What happens next'" in prompt
        assert (prompt.index("what happened")
                < prompt.index("Why it matters")
                < prompt.index("What happens next"))
        # Significance/next steps from source facts only; no
        # invented dates/outcomes when no next step is stated.
        assert "ONLY from facts in the source" in prompt
        assert "no new facts, quotes or statistics" in prompt
        assert "ONLY where the source states them" in prompt
        assert "what remains undecided or awaited" in prompt
        assert "without inventing dates, deadlines or outcomes" in prompt
        # Existing hard rules stay in the brief.
        assert "Never copy a sentence from the source" in prompt
        assert "Never name, credit or link" in prompt


def test_validate_rewrite_missing_required_heading_fails():
    for heading in ("Why it matters", "What happens next"):
        bad = GOOD_REWRITE.replace(heading + "\n\n", "", 1)
        problems = validate_rewrite(
            title=TITLE, source_text=SOURCE_TEXT, rewrite=bad)
        assert any("missing required heading" in p and heading in p
                   for p in problems), (heading, problems)
    # A heading with extra words is not the exact required heading.
    bad = GOOD_REWRITE.replace("Why it matters", "Why it matters now", 1)
    problems = validate_rewrite(
        title=TITLE, source_text=SOURCE_TEXT, rewrite=bad)
    assert any("missing required heading" in p for p in problems)


def test_validate_rewrite_thin_required_section_fails():
    # "Why it matters" with a one-line section (< 25 words) fails
    # even though the heading itself is present and exact.
    start = GOOD_REWRITE.index("Why it matters")
    end = GOOD_REWRITE.index("What happens next")
    bad = (GOOD_REWRITE[:start]
           + "Why it matters\n\nThe result leaves politics finely "
             "balanced.\n\n"
           + GOOD_REWRITE[end:])
    problems = validate_rewrite(
        title=TITLE, source_text=SOURCE_TEXT, rewrite=bad)
    assert any("too thin" in p and "Why it matters" in p
               for p in problems), problems


def test_validate_rewrite_required_headings_case_insensitive():
    lowered = (GOOD_REWRITE
               .replace("Why it matters", "why it matters", 1)
               .replace("What happens next", "WHAT HAPPENS NEXT", 1))
    assert validate_rewrite(
        title=TITLE, source_text=SOURCE_TEXT, rewrite=lowered) == []


def test_verbatim_sentence_fails():
    bad = GOOD_REWRITE + " Spain held a general election on Sunday and the Socialists won a narrow victory in Madrid after a tense campaign."
    problems = validate_rewrite(
        title=TITLE, source_text=SOURCE_TEXT, rewrite=bad)
    assert any("verbatim" in p for p in problems)


def test_invented_quote_fails():
    bad = GOOD_REWRITE.replace(
        "Voters in Spain handed", '"We have won everything," voters in Spain handed')
    problems = validate_rewrite(
        title=TITLE, source_text=SOURCE_TEXT, rewrite=bad)
    assert any("invented quote" in p for p in problems)


def test_banned_phrase_and_source_mention_fail():
    bad = GOOD_REWRITE + " In conclusion, the BBC said the result matters."
    problems = validate_rewrite(
        title=TITLE, source_text=SOURCE_TEXT, rewrite=bad)
    assert any("banned phrase" in p for p in problems)
    assert any("source mention" in p for p in problems)


def test_opening_without_keywords_fails():
    flat = ("The weather was pleasant across the capital on Sunday. "
            + " ".join(["Life went on as usual in the city."] * 60))
    problems = validate_rewrite(
        title=TITLE, source_text=SOURCE_TEXT, rewrite=flat)
    assert any("key terms" in p for p in problems)


def test_title_keywords_and_names():
    kws = title_keywords(TITLE)
    assert "spain" in kws and "election" in kws and "socialists" in kws
    assert "the" not in kws
    names = person_topic_names(
        "Donald Trump meets Keir Starmer in London", "")
    assert "Donald Trump" in names and "Keir Starmer" in names


def test_split_rewrite_headings():
    blocks = split_rewrite(GOOD_REWRITE)
    assert {"type": "h", "text": "Why it matters"} in blocks
    assert {"type": "h", "text": "What happens next"} in blocks
    assert any(isinstance(b, str) and "Voters in Spain" in b for b in blocks)


def test_split_rewrite_drops_leading_title_echo():
    """The LLM often echoes the title as its first line; the title
    is rendered separately, so the echo must not also open the body
    (live Mode R stories showed the title twice). The match ignores
    curly vs straight apostrophes."""
    title = "Why Senegal’s president is threatening to dissolve parliament"
    text = ("Why Senegal's president is threatening to dissolve parliament\n\n"
            "Senegal’s president, Bassirou Diomaye Faye, has warned that he may dissolve parliament.")
    blocks = split_rewrite(text, title=title)
    assert blocks and blocks[0].startswith("Senegal’s president, Bassirou")
    assert not any(title in (b if isinstance(b, str) else b.get("text", ""))
                   for b in blocks)
    # Without a title argument the old behaviour stands.
    assert split_rewrite(text)[0] == {"type": "h", "text": text.splitlines()[0]}


def test_validate_counts_shipped_words_not_raw_words():
    """A rewrite of 204 raw words that ships as 193 (title-echo
    first line + short lines turned into subheads, which the gate
    does not count) must FAIL validation. The validator and the
    sitegen gate must count the same words: three live Mode R
    rewrites of 204 raw / 184-196 shipped words passed validation
    as "done" and then froze every collect cycle and deploy for
    hours (2026-11-30)."""
    cut = (" Regional parties, whose handful of seats now hold the "
           "balance, will be courted by both large blocs in the days "
           "ahead.")
    short = GOOD_REWRITE.replace(cut, "")
    assert _words(short) == 204  # raw count alone would pass
    shipped = [b for b in split_rewrite(short, TITLE)
               if isinstance(b, str)]
    assert sum(_words(b) for b in shipped) == 193
    problems = validate_rewrite(
        title=TITLE, source_text=SOURCE_TEXT, rewrite=short)
    assert problems == ["too short (193 shipped words, need 200)"]


def test_find_source_mentions():
    assert find_source_mentions("as reported by the BBC today") == ["bbc"]
    assert find_source_mentions("plain news text") == []


# --- T20.3 / T20.4: Commons licences + event relevance -------------------


def test_licence_rank():
    assert licence_rank("Public domain") == 0
    assert licence_rank("CC BY-SA 4.0") == 1
    assert licence_rank("CC BY-NC 4.0") is None
    assert licence_rank("CC BY-ND 4.0") is None
    assert licence_rank("Fair use") is None
    assert licence_rank("") is None


def _photo(date_taken, description, licence="Public domain"):
    return CommonsPhoto(
        file_title="File:Spain election Madrid 2026.jpg",
        page_url="https://commons.wikimedia.org/wiki/File:Spain_election.jpg",
        image_url="https://upload.wikimedia.org/x.jpg",
        thumb_url=None, licence=licence, credit="Photo: X, public domain",
        date_taken=date_taken, description=description)


def test_event_relevance_same_event_passes():
    pub = datetime(2026, 11, 30, tzinfo=timezone.utc)
    photo = _photo(datetime(2026, 11, 29, tzinfo=timezone.utc),
                   "Voters queue at a polling station during the Spain election in Madrid.")
    assert is_event_relevant(photo, ["spain", "election", "madrid"], pub)


def test_event_relevance_years_old_fails():
    pub = datetime(2026, 11, 30, tzinfo=timezone.utc)
    photo = _photo(datetime(2019, 4, 28, tzinfo=timezone.utc),
                   "Voters queue at a polling station during the Spain election in Madrid.")
    assert not is_event_relevant(photo, ["spain", "election", "madrid"], pub)


def test_event_relevance_no_date_needs_two_keywords():
    pub = datetime(2026, 11, 30, tzinfo=timezone.utc)
    weak = _photo(None, "A crowd in Madrid.")
    assert not is_event_relevant(weak, ["spain", "election", "madrid"], pub)
    strong = _photo(None, "Spain election night in Madrid, crowds celebrate.")
    assert is_event_relevant(strong, ["spain", "election", "madrid"], pub)


def test_find_event_photo_rejects_stale(monkeypatch):
    pub = datetime(2026, 11, 30, tzinfo=timezone.utc)
    stale = _photo(datetime(2019, 4, 28, tzinfo=timezone.utc),
                   "Spain election in Madrid.")
    monkeypatch.setattr(
        "backend.app.services.commons_images.search_commons",
        lambda name, limit=5: [stale])
    assert find_event_photo(["Spain"], ["spain", "election"], pub) is None


# --- T20.5: providers ----------------------------------------------------


def test_github_models_parses_200(monkeypatch):
    import json

    import backend.app.services.rewrite_providers as rp
    GitHubModelsProvider.reset_circuit()
    payload = {"choices": [{"message": {"content": "rewritten body"}}]}
    monkeypatch.setattr(
        rp, "_curl_post_json",
        lambda *a, **k: (200, json.dumps(payload), ""))
    monkeypatch.setattr(rp, "GITHUB_PACE_SECONDS", 0)
    res = GitHubModelsProvider("tok").rewrite("prompt")
    assert res.ok and res.text == "rewritten body"


def test_github_models_429_retryable_and_no_token(monkeypatch):
    import backend.app.services.rewrite_providers as rp
    GitHubModelsProvider.reset_circuit()
    monkeypatch.setattr(rp, "GITHUB_RETRY_DELAY_S", 0)
    monkeypatch.setattr(rp, "GITHUB_PACE_SECONDS", 0)
    monkeypatch.setattr(
        rp, "_curl_post_json",
        lambda *a, **k: (429, "rate limited", ""))
    res = GitHubModelsProvider("tok").rewrite("prompt")
    assert not res.ok and res.retryable
    assert not GitHubModelsProvider(None).rewrite("prompt").ok
    GitHubModelsProvider.reset_circuit()


def test_pollinations_text_402_retryable(monkeypatch):
    monkeypatch.setattr(
        "backend.app.services.rewrite_providers._post_json",
        lambda *a, **k: (402, {"error": "free limit"}))
    monkeypatch.setattr(
        "backend.app.services.rewrite_providers._pace", lambda *a: None)
    res = PollinationsTextProvider().rewrite("prompt")
    assert not res.ok and res.retryable


def test_pollinations_text_posts_prompt(monkeypatch):
    """The fallback POSTs the prompt as a JSON body (a GET would put
    ~6,000 chars in the URL path and 404 on long rewrites)."""
    seen: dict = {}

    def fake_post(url, payload, headers, timeout_s=90.0):
        seen["url"] = url
        seen["payload"] = payload
        return 200, {"choices": [{"message": {"content": "rewritten body"}}]}

    monkeypatch.setattr(
        "backend.app.services.rewrite_providers._post_json", fake_post)
    monkeypatch.setattr(
        "backend.app.services.rewrite_providers._pace", lambda *a: None)
    res = PollinationsTextProvider().rewrite(
        "Rewrite https://example.com/news/story now.")
    assert res.ok and res.text == "rewritten body"
    assert seen["url"] == "https://text.pollinations.ai/openai"
    assert seen["payload"]["messages"][0]["content"].startswith("Rewrite https")


class _FakeHTTPResponse:
    def __init__(self, status, body):
        self.status = status
        self._body = body.encode("utf-8")

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_post_json_plain_text_200_returns_raw_string(monkeypatch):
    """A 200 whose body is not JSON (Pollinations text answers plain
    text on success) must come back as the raw string — not raise a
    JSONDecodeError that the provider then reports as a 'network
    error'. First live runs: every Pollinations fallback failed this
    way."""
    import urllib.request
    from backend.app.services import rewrite_providers as rp

    monkeypatch.setattr(
        urllib.request, "urlopen",
        lambda req, timeout=90.0: _FakeHTTPResponse(200, "rewritten body"))
    assert rp._post_json("https://example.com/", {}, {}) == (
        200, "rewritten body")
    # And the Pollinations provider accepts that plain-text 200.
    monkeypatch.setattr(rp, "_pace", lambda *a: None)
    res = PollinationsTextProvider().rewrite("prompt")
    assert res.ok and res.text == "rewritten body"


# --- T20.6: image chain --------------------------------------------------


def test_image_chain_prefers_commons(tmp_path, monkeypatch):
    photo = _photo(datetime(2026, 11, 29, tzinfo=timezone.utc),
                   "Spain election Madrid")
    monkeypatch.setattr(
        "backend.app.services.rewrite_images.commons_images.download_photo",
        lambda p: _jpeg_bytes())
    img = fetch_rewrite_image(
        title=TITLE, published_at=datetime(2026, 11, 30),
        feed_image_url="https://example.com/feed.jpg",
        images_dir=tmp_path, min_width=1000,
        search_commons=lambda names, kws, pub: photo)
    assert img.kind == "commons"
    assert img.local_path and (tmp_path / Path(img.local_path).name).is_file()
    assert img.credit and "BBC" not in img.credit


def test_image_chain_openverse_then_feed(tmp_path, monkeypatch):
    """T20.6 (rewritten 2026-12-01): no AI illustrations — the chain
    is Commons real photo, then an Openverse real photo (free,
    commercial use), then the publisher's feed image, downloaded
    and stored (Phase 26: no hotlink ships, ever); no real photo
    anywhere leaves the job image-pending."""
    from backend.app.services.openverse_images import OpenversePhoto
    ov = OpenversePhoto(
        image_url="https://live.staticflickr.com/x.jpg", width=2000,
        height=1200, licence="by-sa",
        credit="Photo: Jane Doe, CC BY-SA 2.0")
    monkeypatch.setattr(
        "backend.app.services.rewrite_images.openverse_images.download_photo",
        lambda p: _jpeg_bytes())
    img = fetch_rewrite_image(
        title=TITLE, published_at=datetime(2026, 11, 30),
        feed_image_url="https://example.com/feed.jpg",
        images_dir=tmp_path, min_width=1000,
        search_commons=lambda names, kws, pub: None,
        search_openverse=lambda kws, title, mw: ov)
    assert img.kind == "openverse"
    assert img.local_path and (tmp_path / Path(img.local_path).name).is_file()
    assert img.credit == "Photo: Jane Doe, CC BY-SA 2.0"
    img2 = fetch_rewrite_image(
        title=TITLE, published_at=datetime(2026, 11, 30),
        feed_image_url="https://example.com/feed.jpg",
        images_dir=tmp_path, min_width=1000,
        search_commons=lambda names, kws, pub: None,
        search_openverse=lambda kws, title, mw: None,
        download_feed=lambda url: _jpeg_bytes())
    # Phase 26: the feed image is stored, never hotlinked.
    assert img2.kind == "feed" and img2.local_path
    assert img2.url is None
    assert (tmp_path / Path(img2.local_path).name).is_file()
    img3 = fetch_rewrite_image(
        title=TITLE, published_at=datetime(2026, 11, 30),
        feed_image_url=None, images_dir=tmp_path, min_width=1000,
        search_commons=lambda names, kws, pub: None,
        search_openverse=lambda kws, title, mw: None)
    assert img3.kind == "" and img3.error


# --- T20.7: worker queue -------------------------------------------------


class _FakeProvider:
    name = "fake"

    def __init__(self, text):
        self.text = text

    def rewrite(self, prompt):
        return ProviderResult(ok=True, text=self.text, model="fake")


def _scratch_db(tmp_path):
    db = tmp_path / "ane.db"
    migrate_mod.migrate(db)
    engine = get_engine(SETTINGS, db_path=db)
    return db, engine


def _now_minus(**kwargs):
    return datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(**kwargs)


def _add_article(session, source_id, slug, published_at, status="pending"):
    article = Article(
        source_id=source_id, canonical_url=f"https://example.com/{slug}",
        normalized_url=f"https://example.com/{slug}", slug=slug,
        title=TITLE, fingerprint=f"fp-{slug}",
        summary="Spain held an election and the Socialists won narrowly.",
        content_mode="B", processing_status="extracted",
        published_at=published_at, original_published_at=published_at,
        rewrite_status=status)
    session.add(article)
    session.flush()
    return article


def test_worker_fresh_first_newest_only(tmp_path, monkeypatch):
    """T20.7 (rewritten 2026-12-01): the fresh step rewrites
    extracted big-four Mode B articles, newest first, and never
    touches an article older than the newest-only cutoff (the
    backfill is off — old excerpts are dropped, not rewritten)."""
    db, engine = _scratch_db(tmp_path)
    monkeypatch.setattr(
        "backend.app.services.rewrite_worker.extraction_mod.extract_url",
        lambda url, **k: {"text": SOURCE_TEXT, "words": _words(SOURCE_TEXT),
                     "fetch_status": 200, "error": None, "html": ""})
    monkeypatch.setattr(
        "backend.app.services.rewrite_worker.fetch_rewrite_image",
        lambda **k: __import__("backend.app.services.rewrite_images",
                               fromlist=["RewriteImage"]).RewriteImage(
            kind="feed",
            local_path="storage/images/rewrite-feed-test.jpg",
            width=1200, height=675))
    with get_session(engine) as session:
        src = Source(name="BBC News", slug="bbc-news",
                     feed_url="https://example.com/rss", is_active=True)
        session.add(src)
        session.flush()
        # Older than the fixed newest-only cutoff
        # (2026-11-30T19:00Z); a relative "2 days ago" stopped
        # being old once the calendar moved past 2026-12-02.
        old = _add_article(session, src.id, "old-story",
                           datetime(2026, 11, 29, 12, 0, 0))
        fresh = _add_article(session, src.id, "fresh-story",
                             _now_minus(minutes=30))
        third = _add_article(session, src.id, "third-story",
                             _now_minus(minutes=60))
        session.commit()
    stats = worker_mod.run_rewrite_step(
        engine, SETTINGS, providers=[_FakeProvider(GOOD_REWRITE)],
        max_seconds=60)
    assert stats["done"] == 2  # fresh + third; pre-cutoff one skipped
    with get_session(engine) as session:
        fresh_row = session.query(Article).filter(
            Article.slug == "fresh-story").one()
        assert fresh_row.rewrite_status == "done"  # fresh first
        assert fresh_row.rewrite_text == GOOD_REWRITE
        assert session.query(Article).filter(
            Article.slug == "third-story").one().rewrite_status == "done"
        assert session.query(Article).filter(
            Article.slug == "old-story").one().rewrite_status == "pending"
    # A second run finds nothing new to rewrite.
    stats = worker_mod.run_rewrite_step(
        engine, SETTINGS, providers=[_FakeProvider(GOOD_REWRITE)],
        max_seconds=60)
    assert stats["done"] == 0
    engine.dispose()


def test_worker_extraction_failure_never_fails_step(tmp_path, monkeypatch):
    db, engine = _scratch_db(tmp_path)
    monkeypatch.setattr(
        "backend.app.services.rewrite_worker.extraction_mod.extract_url",
        lambda url, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    with get_session(engine) as session:
        src = Source(name="CNN Top Stories", slug="cnn",
                     feed_url="https://example.com/rss", is_active=True)
        session.add(src)
        session.flush()
        _add_article(session, src.id, "bad-story",
                     _now_minus(minutes=30))
        session.commit()
    stats = worker_mod.run_rewrite_step(
        engine, SETTINGS, providers=[_FakeProvider(GOOD_REWRITE)],
        max_seconds=60)
    assert stats["attempted"] == 1 and stats["failed"] == 1
    assert stats["done"] == 0
    engine.dispose()


def test_worker_image_pending_keeps_text(tmp_path, monkeypatch):
    db, engine = _scratch_db(tmp_path)
    monkeypatch.setattr(
        "backend.app.services.rewrite_worker.extraction_mod.extract_url",
        lambda url, **k: {"text": SOURCE_TEXT, "words": _words(SOURCE_TEXT),
                     "fetch_status": 200, "error": None, "html": ""})
    monkeypatch.setattr(
        "backend.app.services.rewrite_worker.fetch_rewrite_image",
        lambda **k: __import__("backend.app.services.rewrite_images",
                               fromlist=["RewriteImage"]).RewriteImage(
            kind="", error="no image available"))
    with get_session(engine) as session:
        src = Source(name="Al Jazeera", slug="al-jazeera",
                     feed_url="https://example.com/rss", is_active=True)
        session.add(src)
        session.flush()
        _add_article(session, src.id, "noimg-story",
                     _now_minus(minutes=30))
        session.commit()
    stats = worker_mod.run_rewrite_step(
        engine, SETTINGS, providers=[_FakeProvider(GOOD_REWRITE)],
        max_seconds=60)
    assert stats["image_pending"] == 1 and stats["done"] == 0
    with get_session(engine) as session:
        row = session.query(Article).filter(
            Article.slug == "noimg-story").one()
        assert row.rewrite_status == "image_pending"
        assert row.rewrite_text == GOOD_REWRITE  # text kept for retry
    engine.dispose()


# --- T20.8: newsroom ------------------------------------------------------


def _article_dict(mode="R", **over):
    base = {
        "slug": "spain-election-socialists-win",
        "title": TITLE,
        "summary": "Spain held an election and the Socialists won narrowly.",
        "body_text": "",
        "mode": mode,
        "published_at": _now_minus(minutes=30),
        "original_published_at": _now_minus(minutes=30),
        "discovered_at": datetime(2026, 11, 30, 9, 5, 0),
        "source_name": "BBC News",
        "original_url": "https://example.com/spain",
        "rewrite_text": GOOD_REWRITE,
        "rewrite_image_kind": "openverse",
        "rewrite_image_url": None,
        "rewrite_image_credit": "Photo: Jane Doe, CC BY-SA 2.0",
        "image": {"local_path": "storage/images/rewrite-abc.jpg",
                  "width": 1280, "height": 720,
                  "credits": "Photo: Jane Doe, CC BY-SA 2.0"},
        "feed_image_url": None,
        "category": "world",
        "feed_categories": [],
        "tags": [],
        "related": [],
    }
    base.update(over)
    return base


def test_newsroom_mode_r_no_source_mention():
    newsroom = build_newsroom([_article_dict()], copied={})
    assert newsroom["authors"] == {NEWSROOM_AUTHOR_KEY: {
        "name": "USNews7 Newsroom", "role": "Newsroom",
        "bio": "Written by the USNews7 newsroom."}}
    story = newsroom["stories"][0]
    assert story["mode"] == "R"
    assert story["author"] == NEWSROOM_AUTHOR_KEY
    assert "origin" not in story and "source" not in story
    assert story["image"].startswith("https://raw.githubusercontent.com/")
    assert story["imageCredit"] == "Photo: Jane Doe, CC BY-SA 2.0"
    assert "BBC" not in json.dumps(newsroom)
    assert verify_newsroom(newsroom, [_article_dict()], SETTINGS, {}) == []


def test_newsroom_flags_source_mention():
    bad = _article_dict()
    bad["rewrite_text"] = GOOD_REWRITE + "\n\nAs the BBC reported, the count continued."
    newsroom = build_newsroom([bad], copied={})
    offenders = verify_newsroom(newsroom, [bad], SETTINGS, {})
    assert offenders and any("source mention" in m
                             for o in offenders for m in o["missing"])


def test_newsroom_mode_r_dek_comes_from_rewrite_not_summary():
    """Regression (article 574, 2026-11-30): a Mode R story whose
    feed summary mentions a source ('tells CNN...') failed the
    deploy gate because the dek was taken from the summary. The
    dek must come from the rewrite (our own words); the summary
    is not shipped for Mode R, so a mention in it is harmless."""
    story = _article_dict(
        summary="A source briefed on the meeting tells CNN the talks stalled.")
    newsroom = build_newsroom([story], copied={})
    built = newsroom["stories"][0]
    assert "CNN" not in built["dek"]
    assert built["dek"] and "CNN" not in json.dumps(built)
    assert verify_newsroom(newsroom, [story], SETTINGS, {}) == []


def test_live_newsroom_keeps_mode_r():
    newsroom = build_newsroom([_article_dict()], copied={})
    live = build_live_newsroom(newsroom, None)
    assert len(live["stories"]) == 1
    assert live["stories"][0]["mode"] == "R"


# --- T20.9 / T20.10: migration + wiring ----------------------------------


def test_migration_0009_applies(tmp_path):
    db = tmp_path / "ane.db"
    applied = migrate_mod.migrate(db)
    assert "0009" in applied
    assert migrate_mod.migrate(db) == []  # idempotent


def test_collect_workflow_models_permission_and_rewrite_dispatch():
    text = (PROJECT_ROOT / ".github" / "workflows" / "collect.yml").read_text()
    data = yaml.safe_load(text)
    assert data["permissions"]["models"] == "read"
    assert "REWRITTEN" in text and "rewritten" in text
    run_cycle = (PROJECT_ROOT / "backend" / "app" / "run_cycle.py").read_text()
    assert "run_rewrite_step" in run_cycle
    assert "rewritten" in run_cycle


def test_collect_workflow_passes_github_token_to_cycle():
    """The worker reads GITHUB_TOKEN from the process env; the cycle
    step must export it, or every job silently falls back to the
    slow Pollinations text (first live run: 0 done, 180s burned)."""
    text = (PROJECT_ROOT / ".github" / "workflows" / "collect.yml").read_text()
    data = yaml.safe_load(text)
    jobs = data["jobs"]["collect"]["steps"]
    cycle = next(s for s in jobs
                 if s.get("name") == "Run one full collection cycle")
    assert cycle["env"]["GITHUB_TOKEN"] == "${{ secrets.GITHUB_TOKEN }}"


class _FailProvider:
    def __init__(self, name, error):
        self.name = name
        self._error = error

    def rewrite(self, prompt):
        return ProviderResult(ok=False, model=self.name,
                              error=self._error, retryable=True)


def test_rewrite_text_keeps_all_provider_errors():
    """When the primary fails and the fallback fails too, the stored
    error must name both — the primary's cause must not be hidden
    behind the fallback's."""
    article = type("A", (), {"title": TITLE})()
    settings = load_settings(env={"ANE_DB_PATH": ":memory:"})
    text, model, error = worker_mod._rewrite_text(
        article, SOURCE_TEXT,
        [_FailProvider("github-models", "no GITHUB_TOKEN available"),
         _FailProvider("pollinations-text", "HTTP 402 free limit")],
        settings)
    assert text is None
    assert "github-models" in error and "no GITHUB_TOKEN" in error
    assert "pollinations-text" in error and "402" in error


def test_extract_url_measure_images_false_skips_measuring(monkeypatch):
    """The rewrite path extracts with measure_images=False: the
    ladder must not spend up to 8 x 15 s measuring image candidates
    it never uses (first live runs: ~135 s/job, 1 of 14 finishing
    inside the 180 s step budget)."""
    from backend.worker import extractor as worker_extractor

    html = ('<html><head>'
            '<meta property="og:image" content="https://example.com/og.jpg">'
            '</head><body><p>' + 'word ' * 250 + '</p></body></html>')
    measured: list = []
    monkeypatch.setattr(worker_extractor, "fetch_html",
                        lambda url, timeout=25: (200, html, None, url))
    monkeypatch.setattr(worker_extractor, "measure_image",
                        lambda url, timeout=15: measured.append(url) or (800, 450, None))
    res = worker_extractor.extract_url(
        "https://example.com/story", measure_images=False)
    assert res["words"] >= 200 and measured == []
    assert res["image"] is None and res["image_tried"] == []
    # Default behaviour unchanged: images are measured.
    res2 = worker_extractor.extract_url("https://example.com/story")
    assert measured and res2["image"] is not None
