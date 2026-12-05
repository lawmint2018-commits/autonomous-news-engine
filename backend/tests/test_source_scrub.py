"""Source-name scrub tests (owner order 2026-11-30).

No publisher name may appear in the TEXT of an article on the
site — body, dek or summary. Titles stay exactly as they are.
The fixtures below are the real phrases found in the live DB
on 2026-11-30 (34 published articles), plus the false positives
the detector must NOT touch (a person's surname, a common noun,
a political party, a satellite).
"""

from __future__ import annotations

import uuid

from backend.app import migrate as migrate_mod
from backend.app.config import load_settings
from backend.app.database import get_engine, get_session
from backend.app.models import Article, Source
from backend.app.services import permission_manager as pm
from backend.app.services import publishing_engine as pub
from backend.app.services.article_discovery import make_slug
from backend.app.services.fingerprints import exact_fingerprint
from backend.app.services.rewrite import (
    find_source_mentions,
    validate_rewrite,
)
from backend.app.services.source_manager import add_source
from backend.app.services.source_scrub import (
    SOURCE_MENTION_PATTERNS,
    scrub_source_names,
)

SETTINGS = load_settings(env={})

# --- The scrub: real phrases from the live DB -----------------------


def test_scrub_possessive_drops_to_the_name():
    cleaned, removed = scrub_source_names(
        "CNN\u2019s Audie Cornish and the Group Chat break down "
        "whether GOP voters should flee Texas.")
    assert cleaned == (
        "Audie Cornish and the Group Chat break down whether GOP "
        "voters should flee Texas.")
    assert removed == ["cnn"]
    assert find_source_mentions(cleaned) == []


def test_scrub_possessive_all_reporters():
    for name in ("Fred Pleitgen", "Alayna Treene", "Derek Van Dam",
                 "Becky Anderson", "Jeremy Diamond", "Jeff Zeleny"):
        cleaned, _ = scrub_source_names(
            f"CNN\u2019s {name} has the latest.")
        assert cleaned == f"{name} has the latest.", cleaned
        assert find_source_mentions(cleaned) == []
    cleaned, _ = scrub_source_names(
        "Al Jazeera\u2019s Virginia Pietromarchi reports from Madrid.")
    assert cleaned == "Virginia Pietromarchi reports from Madrid."


def test_scrub_subject_position_becomes_role_noun():
    cleaned, _ = scrub_source_names(
        "CNN is tracking TSA security wait times at 15 major "
        "airports across the United States.")
    assert cleaned == (
        "The broadcaster is tracking TSA security wait times at "
        "15 major airports across the United States.")
    cleaned, _ = scrub_source_names(
        "As theories fly about the latest \u2018sex slump\u2019, the "
        "Guardian sought the views of people.")
    assert cleaned == (
        "As theories fly about the latest \u2018sex slump\u2019, the "
        "newspaper sought the views of people.")


def test_scrub_sentence_junction_gets_a_full_stop():
    """Two mashed feed sentences ("...and experts Channel 4
    should not air...") get a full stop and a capitalised role
    noun — the text stays grammatical."""
    cleaned, _ = scrub_source_names(
        "Observer editor defends coverage but MP says Channel 4 "
        "documentary and media must focus on survivors and experts "
        "Channel 4 should not air its forthcoming documentary.")
    assert cleaned == (
        "Observer editor defends coverage but MP says documentary "
        "and media must focus on survivors and experts. The "
        "broadcaster should not air its forthcoming documentary.")


def test_scrub_infinitive_subject_forms():
    cleaned, _ = scrub_source_names(
        "Phillips also called on Channel 4 not to broadcast its "
        "documentary.")
    assert cleaned == (
        "Phillips also called on the broadcaster not to broadcast "
        "its documentary.")
    cleaned, _ = scrub_source_names(
        "But activist Viv Gordon, who organised an open letter "
        "urging Channel 4 to withdraw the documentary, said it "
        "lacked survivor voices.")
    assert cleaned == (
        "But activist Viv Gordon, who organised an open letter "
        "urging the broadcaster to withdraw the documentary, said "
        "it lacked survivor voices.")


def test_scrub_bbc_sport_and_award():
    cleaned, _ = scrub_source_names(
        "As accusations and denials swirl, BBC Sport looks at "
        "ball-tracking data in the search for clues.")
    assert cleaned == (
        "As accusations and denials swirl, the sports desk looks "
        "at ball-tracking data in the search for clues.")
    cleaned, _ = scrub_source_names(
        "Erin Boothman, Mia Brookes and Filip Nowacki are "
        "shortlisted for BBC Young Sports Personality of the Year.")
    assert cleaned == (
        "Erin Boothman, Mia Brookes and Filip Nowacki are "
        "shortlisted for Young Sports Personality of the Year.")


def test_scrub_attribution_clauses_drop_whole():
    cleaned, _ = scrub_source_names(
        "Prominent human rights experts surveyed by the Guardian "
        "warn of the \u2018weaponising of morality\u2019.")
    assert cleaned == (
        "Prominent human rights experts warn of the "
        "\u2018weaponising of morality\u2019.")
    cleaned, _ = scrub_source_names(
        "Acquired for the BBC, the princess\u2019s deeply personal "
        "film explores life beyond diagnosis.")
    assert cleaned == (
        "The princess\u2019s deeply personal film explores life "
        "beyond diagnosis.")
    cleaned, _ = scrub_source_names(
        "Trump told CNBC he had spoken to the board.")
    assert cleaned == "Trump said he had spoken to the board."
    cleaned, _ = scrub_source_names(
        "President Donald Trump told Axios on Sunday that he "
        "doesn\u2019t know.")
    assert cleaned == (
        "President Donald Trump said on Sunday that he "
        "doesn\u2019t know.")


def test_scrub_tells_publisher_becomes_says():
    cleaned, _ = scrub_source_names(
        "A source briefed on Sunday\u2019s meeting tells CNN Gadi "
        "Eisenkot remains committed.")
    assert cleaned == (
        "A source briefed on Sunday\u2019s meeting says Gadi "
        "Eisenkot remains committed.")


def test_scrub_cnn_underscored_drops():
    cleaned, _ = scrub_source_names(
        "CNN Underscored editors love Quince\u2019s affordable "
        "alternatives to luxury clothing.")
    assert cleaned == (
        "Editors love Quince\u2019s affordable alternatives to "
        "luxury clothing.")
    cleaned, _ = scrub_source_names(
        "Discover the best Cyber Monday deals, all handpicked by "
        "CNN Underscored\u2019s gift guide editor.")
    assert cleaned == (
        "Discover the best Cyber Monday deals, all handpicked by "
        "gift guide editor.")


def test_scrub_vetted_by_tail_and_trailing_dash():
    cleaned, _ = scrub_source_names(
        "The 200 very best Cyber Monday deals and sales \u2013 "
        "vetted by Guardian US\n\n"
        "Cyber Monday brings a fresh wave of sales.")
    assert cleaned == (
        "The 200 very best Cyber Monday deals and sales\n\n"
        "Cyber Monday brings a fresh wave of sales.")
    cleaned, _ = scrub_source_names(
        "We found deals for Apple MacBooks, vetted by the "
        "Guardian US Apple products are beautiful.")
    assert cleaned == (
        "We found deals for Apple MacBooks, Apple products are "
        "beautiful.")


def test_scrub_on_publisher_before_preposition():
    cleaned, _ = scrub_source_names(
        "Trump delivered a message in an exclusive live interview "
        "on Fox News from Shenzhen, China.")
    assert cleaned == (
        "Trump delivered a message in an exclusive live interview "
        "from Shenzhen, China.")


def test_scrub_preposition_object_drops():
    """A publisher as the object of "to" / "with" / "for" drops
    with its preposition ("speaks to CNN about..." -> "speaks
    about..."). "from" is excluded: it introduces publisher
    lists, which the list-aware drop handles."""
    cleaned, _ = scrub_source_names(
        "Actor and activist Liev Schreiber speaks to CNN about "
        "his visits to Ukraine.")
    assert cleaned == (
        "Actor and activist Liev Schreiber speaks about his "
        "visits to Ukraine.")
    cleaned, _ = scrub_source_names(
        "Newsclips in this episode from BBC News, Associated "
        "Press, DW News, Robert H Jackson Centre, AP Archive, "
        "Channel 4 news and Al Jazeera English.")
    assert cleaned == (
        "Newsclips in this episode from Robert H Jackson Centre.")


def test_scrub_list_drops_each_publisher_item():
    cleaned, removed = scrub_source_names(
        "Newsclips in this episode from BBC News, Associated "
        "Press, DW News, Robert H Jackson Centre, AP Archive, "
        "Channel 4 news and Al Jazeera English.")
    assert cleaned == (
        "Newsclips in this episode from Robert H Jackson Centre.")
    assert "bbc" in removed and "associated press" in removed
    assert "dw news" in removed and "ap archive" in removed
    assert "channel 4" in removed and "al jazeera" in removed


def test_scrub_conversation_weekly_forms():
    cleaned, _ = scrub_source_names(
        "\u201cNothing has really quite approached this level of "
        "hostility we\u2019re seeing coming from President Trump,"
        "\u201d explains Carrie McDougall, an associate professor "
        "at Melbourne Law School, speaking on The Conversation "
        "Weekly podcast.")
    assert cleaned == (
        "\u201cNothing has really quite approached this level of "
        "hostility we\u2019re seeing coming from President Trump,"
        "\u201d explains Carrie McDougall, an associate professor "
        "at Melbourne Law School, speaking on a podcast.")
    cleaned, _ = scrub_source_names(
        "This episode of The Conversation Weekly was hosted by "
        "Justin Bergman.")
    assert cleaned == (
        "This episode of the podcast was hosted by Justin Bergman.")
    cleaned, _ = scrub_source_names(
        "Gemma Ware is head of audio at The Conversation UK.")
    assert cleaned == "Gemma Ware is head of audio."
    cleaned, _ = scrub_source_names(
        "Listen to The Conversation Weekly via any of the apps "
        "listed above.")
    assert cleaned == (
        "Listen to the podcast via any of the apps listed above.")


def test_scrub_senior_contributor_capitalised():
    cleaned, _ = scrub_source_names(
        "CNN senior political contributor Scott Jennings said on "
        "\u201cState of the Union\u201d that he would resign.")
    assert cleaned == (
        "Senior political contributor Scott Jennings said on "
        "\u201cState of the Union\u201d that he would resign.")


def test_scrub_keeps_legitimate_commas_after_prepositions():
    """A comma after a preposition is a real list comma
    ("work for, consult", "traveling to, from") — the cleanup
    must not strip it."""
    cleaned, _ = scrub_source_names(
        "Carrie McDougall does not work for, consult, own shares "
        "in or receive funding from any company.")
    assert "does not work for, consult, own shares" in cleaned
    cleaned, _ = scrub_source_names(
        "CNN is tracking delays for flights traveling to, from or "
        "within the US using data from FlightAware.")
    assert "traveling to, from or within the US" in cleaned


# --- False positives: must be untouched ------------------------------


def test_scrub_leaves_false_positives_alone():
    cases = [
        "Martha Lane Fox wrote the report.",
        "More than 6 million adults would refuse vaccinations "
        "because their parent or guardian would refuse.",
        "Eye in the Sky is a photo of the night sky.",
        "The report appeared first on The White House website.",
        "Treating these two things as identical can leave Veterans "
        "out of the conversation.",
        "Yale Humanitarian Research Lab informed that over 38,000 "
        "children have been taken from Ukraine to Russia.",
        "A new political nonprofit aims to recruit future leaders.",
        "Extreme global heat caused an unprecedented decline in "
        "water levels.",
        "The model maps the Potomac River corridor, extending from "
        "the hills and floodplains.",
        "Patrick Forbes, who interviewed Edwards for the separate "
        "film, said the programme gave him a tough examination.",
        "His People\u2019s Party would need support from far-right "
        "Vox to secure a parliamentary majority.",
        "The satellite, Sputnik-S, was assembled several years ago.",
        "Congress also faces a budget deadline on 11 December.",
    ]
    for text in cases:
        cleaned, removed = scrub_source_names(text)
        assert cleaned == text, (text, cleaned)
        assert removed == [], (text, removed)
        assert find_source_mentions(text) == [], text


def test_scrub_leaves_cnbc_vs_nbc_alone():
    """CNBC is a different publisher from NBC — but it IS a
    publisher, so it is scrubbed; NBC inside CNBC is not."""
    cleaned, removed = scrub_source_names(
        "Trump told CNBC he had spoken to the board.")
    assert cleaned == "Trump said he had spoken to the board."
    assert removed == ["cnbc"]
    assert find_source_mentions("Trump told CNBC he spoke.") == ["cnbc"]


# --- The detector ------------------------------------------------------


def test_find_source_mentions_contract():
    assert find_source_mentions("as reported by the BBC today") == ["bbc"]
    assert find_source_mentions("plain news text") == []
    assert find_source_mentions("vetted by Guardian US") == [
        "guardian", "guardian us"]
    assert find_source_mentions("their parent or guardian") == []
    assert find_source_mentions("the Guardian sought comment") == [
        "guardian", "the guardian"]
    assert find_source_mentions("A new political nonprofit") == []
    assert find_source_mentions("an unprecedented decline") == []
    assert find_source_mentions("from the hills and floodplains") == []


def test_detector_patterns_are_word_bounded():
    """No bare "guardian" (common noun), "fox", "sky", "ap",
    "dw", "the independent" or "the conversation" in the
    pattern list — those would false-fire."""
    for banned in ("guardian", "fox", "sky", "ap", "dw",
                   "the independent", "the conversation"):
        assert banned not in SOURCE_MENTION_PATTERNS, banned


# --- The rewrite validator ----------------------------------------------


def test_validate_rewrite_guardian_us_fails():
    from backend.tests.test_phase20_rewrite import (
        GOOD_REWRITE, SOURCE_TEXT, TITLE)
    bad = GOOD_REWRITE + (
        " The best deals were vetted by Guardian US this week.")
    problems = validate_rewrite(
        title=TITLE, source_text=SOURCE_TEXT, rewrite=bad)
    assert any("source mention" in p for p in problems)


def test_validate_rewrite_lowercase_guardian_passes():
    """The common noun "guardian" must not fail a rewrite (the
    live vaccinations article carries it)."""
    from backend.tests.test_phase20_rewrite import (
        GOOD_REWRITE, SOURCE_TEXT, TITLE)
    good = GOOD_REWRITE.replace(
        "Voters in Spain handed",
        "Parents or guardians in Spain handed")
    problems = validate_rewrite(
        title=TITLE, source_text=SOURCE_TEXT, rewrite=good)
    assert not any("source mention" in p for p in problems), problems


# --- Pipeline: scrub at extract and publish -----------------------------


def _migrated_db(tmp_path, name="test.db"):
    db_path = tmp_path / name
    migrate_mod.migrate(db_path)
    return db_path


def _session(db_path):
    return get_session(get_engine(SETTINGS, db_path=db_path))


def _make_source(session, slug, full_text=False, images=False,
                 basis="public_domain"):
    return add_source(
        session, name=f"Source {slug}", slug=slug,
        feed_url=f"https://example.com/{slug}.xml",
        permission_full_text=full_text, permission_images=images,
        permission_basis=basis)


def _make_article(session, source, title, url, *, content_mode="B",
                  status="extracted", body=None, summary=None):
    article = Article(
        source_id=source.id, canonical_url=url, normalized_url=url,
        original_url=url, slug=make_slug(title, url), title=title,
        fingerprint=exact_fingerprint(url, title),
        public_id=uuid.uuid4().hex,
        processing_status=status, content_mode=content_mode,
        summary=summary, body_text=body,
        word_count=len((body or "").split()),
        permission_full_text=bool(source.permission_full_text),
        permission_images=bool(source.permission_images))
    session.add(article)
    session.flush()
    return article


def _words(n):
    return ("word " * n).strip()


def test_apply_mode_scrubs_mode_b_excerpt(tmp_path):
    """A Mode B excerpt naming its publisher is stored clean."""
    db_path = _migrated_db(tmp_path)
    with _session(db_path) as session:
        source = _make_source(session, "cnn-test")
        article = _make_article(
            session, source, "BBC Sound of 2027: Meet your new "
                             "favourite artists",
            "https://example.com/cnn/1",
            summary="CNN\u2019s Audie Cornish breaks down the list.")
        applied = pm.apply_mode(
            article, source,
            {"text": _words(300), "words": 300,
             "extractor": "trafilatura", "image": None},
            session=session)
        assert applied["mode"] == "B"
        assert article.summary == (
            "Audie Cornish breaks down the list.")
        assert find_source_mentions(article.summary) == []
        # The title is never touched.
        assert article.title == (
            "BBC Sound of 2027: Meet your new favourite artists")


def test_apply_mode_scrubs_mode_a_body(tmp_path):
    """A Mode A body naming its publisher is stored clean, with
    the version row carrying the scrubbed text."""
    db_path = _migrated_db(tmp_path)
    with _session(db_path) as session:
        source = _make_source(session, "nasa-test", full_text=True,
                              images=True)
        article = _make_article(
            session, source, "NASA headline",
            "https://example.com/nasa/1", content_mode="A")
        body = ("Trump delivered a message in an exclusive live "
                "interview on Fox News from Shenzhen, China. "
                + _words(300))
        applied = pm.apply_mode(
            article, source,
            {"text": body, "words": len(body.split()),
             "extractor": "trafilatura", "image": None},
            session=session)
        assert applied["mode"] == "A"
        assert "Fox News" not in article.body_text
        assert article.body_text.startswith(
            "Trump delivered a message in an exclusive live "
            "interview from Shenzhen, China.")
        assert find_source_mentions(article.body_text) == []


def test_publish_scrubs_excerpt_and_keeps_title(tmp_path):
    """Publish is the belt-and-braces pass: a Mode B excerpt
    extracted before the scrub existed is cleaned at publish,
    and the title stays exactly as it is."""
    db_path = _migrated_db(tmp_path)
    with _session(db_path) as session:
        source = _make_source(session, "cnn-test")
        article = _make_article(
            session, source,
            "The Guardian view on social animals: nature can teach "
            "us about life, but not how to live",
            "https://example.com/cnn/2",
            summary="CNN\u2019s Audie Cornish breaks down the list.")
    engine = get_engine(SETTINGS, db_path=db_path)
    try:
        with get_session(engine) as session:
            article = session.get(Article, article.id)
            source = session.get(Source, article.source_id)
            result = pub.publish_article(
                article, source, session,
                site_root="https://usnews7.com", settings=SETTINGS)
    finally:
        engine.dispose()
    assert result["status"] == "published", result
    assert result["mode"] == "B"
    with _session(db_path) as session:
        fresh = session.get(Article, article.id)
        assert fresh.summary == "Audie Cornish breaks down the list."
        assert find_source_mentions(fresh.summary) == []
        assert fresh.title == (
            "The Guardian view on social animals: nature can teach "
            "us about life, but not how to live")


# --- Sentence splitter abbreviation guard (Phase 8 round 3) ---------
# The unguarded splitter cut "Earth planning date: Friday, Dec.
# 4, 2026" after "Dec.", shipping the truncated summary item
# "…Dec." and leaving "4, 2026" as a stray body paragraph.


def test_split_sentences_keeps_abbreviation_dates_whole():
    from backend.app.services.source_scrub import split_sentences

    assert split_sentences(
        "Earth planning date: Friday, Dec. 4, 2026. "
        "When Curiosity descended, a camera filmed it.") == [
        "Earth planning date: Friday, Dec. 4, 2026.",
        "When Curiosity descended, a camera filmed it."]
    assert split_sentences(
        "The meeting is on Jan. 15, 2027. All are welcome.") == [
        "The meeting is on Jan. 15, 2027.", "All are welcome."]
    assert split_sentences(
        "Dr. Smith arrived. He spoke to U.S. forces.") == [
        "Dr. Smith arrived.", "He spoke to U.S. forces."]
    assert split_sentences("It was 3 p.m. The crowd left.") == [
        "It was 3 p.m.", "The crowd left."]
    # A month / U.S. / No. only stays whole before a digit.
    assert split_sentences(
        "The U.S. 5th Fleet sailed. All hands on deck.") == [
        "The U.S. 5th Fleet sailed.", "All hands on deck."]
    assert split_sentences(
        "He lives in the U.S. The weather is nice.") == [
        "He lives in the U.S.", "The weather is nice."]
    assert split_sentences(
        "See No. 5 on the list. It is important.") == [
        "See No. 5 on the list.", "It is important."]
    assert split_sentences(
        "The event is in Dec. It will be cold.") == [
        "The event is in Dec.", "It will be cold."]
    assert split_sentences(
        "J. Smith wrote the report. It was thorough.") == [
        "J. Smith wrote the report.", "It was thorough."]
    # A real sentence end still splits.
    assert split_sentences("He left. She stayed.") == [
        "He left.", "She stayed."]
    assert split_sentences("") == []


def test_trim_to_last_sentence_keeps_abbreviation_date():
    from backend.app.services.source_scrub import _trim_to_last_sentence

    # Before the guard this trimmed to "…Dec." — the date is not
    # a sentence end, so the text comes back unchanged.
    assert _trim_to_last_sentence(
        "Earth planning date: Friday, Dec. 4, 2026") == \
        "Earth planning date: Friday, Dec. 4, 2026"


def test_scrub_breaks_runon_byline_date_lede():
    from backend.app.services.source_scrub import scrub_dek_leaks

    runon = (
        "Written by Michelle Minitti, MAHLI Deputy Principal "
        "Investigator Earth planning date: Friday, Dec. 4, 2026 "
        "When Curiosity descended into Gale Crater more than 14 "
        "years ago, a small camera filmed the descent.")
    assert scrub_dek_leaks(runon) == (
        "Written by Michelle Minitti, MAHLI Deputy Principal "
        "Investigator. Earth planning date: Friday, Dec. 4, 2026. "
        "When Curiosity descended into Gale Crater more than 14 "
        "years ago, a small camera filmed the descent.")
    # Anything else comes back unchanged.
    clean = "A normal clean summary sentence. Nothing to fix here."
    assert scrub_dek_leaks(clean) == clean
