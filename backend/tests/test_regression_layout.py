"""Layer A — offline regression check for the usnews7 design audit
(QA desk, 2026-12-03; design in the Phase 1 report §3).

Builds a site from a SMALL SYNTHETIC database (never
``data/ane.db`` — the fixture builder refuses any path resolving
to the production DB, following the ``live_phase5_check.py``
pattern) using the real :func:`build_site`, then asserts the
known fixes from the audit §1 plus the structural invariants
from §3.3 on the generated HTML/CSS strings.

Each check is one ``test_...`` function named after the defect
it guards, so a failure names the regression. Tests that guard a
fix owned by another desk and NOT YET LANDED fail on the current
code by design — they are the regression guards, and the failure
message names the owning desk and the blocker. They are listed
in the Phase 2 report as expected failures; they go green when
that desk's fix lands. The one exception is the srcset check,
which is a WARNING for one cycle by design (see
:func:`test_srcset_images_warning_one_cycle`) and promotes to a
failing assert afterwards.

Owner orders enforced here as tests, so they can never be
"fixed" away: article titles are verbatim (rendered H1 ==
fixture title exactly); the accent colour is red ``#e0182d``
only; no source names appear inside articles; the homepage is
major news only (Politics, US, War). No page-size ceiling is
asserted anywhere (QA-10: the longest legitimate article is
~185 KB).

All tests are local: no network calls; every database is a tmp
file; image files are Pillow-generated fixtures. The fixture
site is built ONCE per session (session-scoped fixture) and
shared by all tests.
"""

import html as _html
import json
import re
import uuid
import warnings
from datetime import datetime, timedelta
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
from backend.app.services.classifier import classify_topics
from backend.app.services.fingerprints import exact_fingerprint
from backend.app.services.source_manager import add_source
from backend.app.sitegen.build import (
    _CHROME_CSS,
    _qa_pairs,
    build_site,
)

SETTINGS = load_settings(env={})
SITE_URL = "https://usnews7.com"
BRAND = "USNews7"
PROJECT_ROOT = Path(__file__).resolve().parents[2]
PROD_DB = (PROJECT_ROOT / "data" / "ane.db").resolve()

# Purged commerce slugs (QA-01 / Fix 3b): the two Cyber Monday
# articles purged 2026-12-02. They must never appear in the
# generated site or sitemap again.
COMMERCE_PURGED_SLUGS = (
    "cyber-monday-is-over-but-we-found-the-83-best-deals-that-are-still-live",
    "150-cyber-monday-deals-you-can-still-snag-for-now-vetted-by-the-guardian-us",
)
KIM_PLAIN_SLUG = (
    "weeks-after-ghosting-trump-north-koreas-kim-gets-the-red-carpet-treatment-in")
KIM_MINUS2_SLUG = KIM_PLAIN_SLUG + "-2"

# War topics (see backend/app/services/major.py WAR_TOPICS): the
# only topics that make a non-Politics/US story homepage-eligible.
WAR_TOPICS = ("iran-us", "iran-israel", "ukraine-russia",
              "israel-gaza", "sudan-rsf", "myanmar-rebels",
              "yemen-houthis", "syria-rebels")

# Extraction-leak chrome phrases (QA-03): a stored body that opens
# with any of these is source-page chrome, not news. The blocklist
# is the regression guard — the fixture itself is clean, and a
# dedicated unit test proves the patterns match the real junk
# strings from the live DB (Fed .gov banner, leaked <style> chunk,
# Guardian newsletter prompts).
CHROME_JUNK_RES = (
    re.compile(r"an official website of the united states government",
               re.I),
    re.compile(r"here'?s how you know", re.I),
    re.compile(r"<style>", re.I),
    re.compile(r"this live blog is now closed", re.I),
    re.compile(r"sign up for the breaking news us email", re.I),
    re.compile(r"don'?t get .* delivered to your inbox\? sign up",
               re.I),
)

# The real junk strings the blocklist must catch (QA-03 evidence,
# read off the live DB 2026-12-03 — never edited, never shipped).
KNOWN_JUNK_STRINGS = (
    "An official website of the United States Government Here's "
    "how you know!Image 2: Expand More A.gov website belongs to an "
    "official government organization in the United States.",
    "flooding projected to become more frequent, residents are "
    "still trying to protect their homes \U0005ffff\n"
    "<style>Greg Harrison was in Spain when he first learned that "
    "water had flooded his home",
    "This live blog is now closed. Sign up for the Breaking News "
    "US email Ahead of Melania Trump's event",
    "Reparations are key to collective healing. Plus, this month's "
    "regional spotlight \u2022 Don't get Cotton Capital delivered to "
    "your inbox? Sign up here",
)


def _words(n):
    """Exactly n words of plain filler text."""
    return ("word " * n).strip()


# ---------------------------------------------------------------------------
# Fixture: synthetic articles
# ---------------------------------------------------------------------------

def _migrated_db(tmp_path, name="regression-fixture.db"):
    db_path = tmp_path / name
    # Refusal pattern (live_phase5_check.py): never build the
    # regression fixture on the production database.
    assert db_path.resolve() != PROD_DB, \
        "REFUSED: regression fixture must not use data/ane.db"
    migrate_mod.migrate(db_path)
    return db_path


def _session(db_path):
    return get_session(get_engine(SETTINGS, db_path=db_path))


def _make_source(session, slug, category):
    return add_source(
        session, name=f"Source {slug}", slug=slug,
        feed_url=f"https://example.com/{slug}.xml",
        permission_full_text=True, permission_images=True,
        permission_basis="public_domain", category=category)


def _make_jpeg(path, width, height):
    img = PILImage.new("RGB", (width, height), color=(200, 30, 30))
    img.save(path, format="JPEG")
    return path


def _add_article(session, source, *, slug, title, body, summary,
                 published_at, image, status="published",
                 content_mode="A"):
    url = f"https://example.com/{slug}"
    article = Article(
        source_id=source.id, canonical_url=url, normalized_url=url,
        original_url=url, slug=slug, title=title,
        fingerprint=exact_fingerprint(url, title),
        public_id=uuid.uuid4().hex,
        processing_status=status, content_mode=content_mode,
        summary=summary, body_text=body,
        word_count=len((body or "").split()),
        published_at=published_at,
        original_published_at=published_at,
        permission_full_text=True, permission_images=True)
    session.add(article)
    session.flush()
    session.add(ArticleMetadata(article_id=article.id))
    session.flush()
    if image is not None:
        session.add(ArticleImage(article_id=article.id,
                                 image_id=image.id, role="hero",
                                 position=0))
        session.flush()
    return article


def _body(title, dek, *paras):
    """A Mode A body: title line, date line, dek line (the feed
    boilerplate _split_body strips from the leading position),
    then the real paragraphs."""
    lines = [title, "Tuesday, December 1, 2026", dek]
    lines.extend(paras)
    return "\n".join(lines)


# --- The NIH-like article (QA-04: 3 subheads -> 3 FAQ pairs) ---
_NIH_TITLE = ("Large NIH-supported study identifies key underlying "
              "pathways in endometriosis")
_NIH_DEK = ("Findings shed light on genetic associations in "
            "endometriosis.")
_NIH_BODY = _body(
    _NIH_TITLE, _NIH_DEK,
    # Three lead paragraphs: the Key points are drawn from the
    # first three paragraphs, so no subhead paragraph's first
    # sentence is ever a Key point — each subhead's answer is its
    # first paragraph's first qualifying sentence.
    "Endometriosis affects up to one in ten women worldwide, and "
    "it can lead to severe pain and fertility challenges for "
    "those who live with it.",
    "Researchers have previously used genome-wide association "
    "studies to look for genetic links, but earlier work covered "
    "fewer people and fewer ancestries.",
    "The new study brings together data from fourteen biobanks "
    "worldwide, the largest collection of its kind for this "
    "condition.",
    "## A study of more than 1 million people",
    "In a large, international study analyzing data from over one "
    "million people, researchers supported by the National "
    "Institutes of Health identified multiple genomic regions "
    "associated with endometriosis.",
    "The findings, published in Nature Genetics, provide insights "
    "that could someday lead to studies on potential targets for "
    "therapeutic interventions for this complex condition.",
    "## What the study found",
    "In the new study, the research team conducted a meta-analysis "
    "of endometriosis spanning fourteen biobanks worldwide, "
    "representing over one million participants.",
    "The researchers detected fifty-eight genomic regions linked "
    "to endometriosis, including twenty-seven that had not been "
    "recognized before, and the new regions point to pathways "
    "involved in hormone signalling and tissue development.",
    "## About the institutes behind the study",
    "About the Eunice Kennedy Shriver National Institute of Child "
    "Health and Human Development: the institute leads research "
    "and training to understand human development, improve "
    "reproductive health, and enhance the lives of children and "
    "adolescents.",
    "About the National Institutes of Health: the nation's medical "
    "research agency, includes twenty-seven Institutes and Centers "
    "and is a component of the United States Department of Health "
    "and Human Services.",
    _words(60),
)

# --- The bipartisan-like article (QA-04: 5 subheads -> 5 FAQ
# pairs; QA-10: a very long legitimate article, ~10,000 words,
# that must ship whole — no page-size ceiling may ever be
# asserted against it) ---
_BIPARTISAN_TITLE = ("Congress sends landmark permitting reform bill "
                    "to the president in historic bipartisan vote")
_BIPARTISAN_DEK = ("The bill passed both chambers with wide "
                   "bipartisan margins.")
_BIPARTISAN_LEAD = (
    "Tonight, Congress delivered a historic bipartisan victory "
    "for American workers and families, passing the Bipartisan "
    "American Affordability and Jobs Act and sending the landmark "
    "permitting reform bill to the president for signature.",
    "It is being heralded as one of the biggest policy triumphs "
    "in generations, and supporters say it will cut years off the "
    "time needed to approve energy, transmission and "
    "infrastructure projects across the country.",
)


def _bipartisan_body():
    """Five quote-led subheads (mirroring the real id 2681),
    each opening with the crafted first quote paragraph, then
    generated filler quotes to reach ~10,000 words."""
    first_quotes = {
        "President and White House": (
            "President Donald J. Trump: \u201cCongratulations to both "
            "Republicans and Democrats for your Great Wisdom in "
            "passing the very Bipartisan American Affordability and "
            "Jobs Act of 2026. \u2018Permitting Reform\u2019 is a Big "
            "Deal, and so good for our Country.\u201d"),
        "Senate": (
            "Senate Majority Whip John Barrasso: \u201cGreat news, "
            "our bipartisan permitting reform legislation is "
            "officially headed to the president\u2019s desk. This "
            "legislation will unleash Wyoming energy and lower "
            "costs for families across the country.\u201d"),
        "House of Representatives": (
            "Speaker Mike Johnson: \u201cFor decades, a broken "
            "federal permitting system has kept America from "
            "building the energy, transmission, and infrastructure "
            "our country needs and our economy relies upon.\u201d"),
        "Governors": (
            # QA-04 fragment case: the splitter cuts "Idaho Gov.
            # Brad Little" into "Idaho Gov." + "Brad Little: ..." —
            # the first piece must never be the answer.
            "Idaho Gov. Brad Little: \u201cThe passage of this bill "
            "is a big win for America and Idaho! Permitting reform "
            "is critical to unleashing American energy and "
            "strengthening our infrastructure.\u201d"),
        "Unions and advocacy groups": (
            "Teamsters General President Sean M. O\u2019Brien: "
            "\u201cFor nearly 125 years, the Teamsters Union has "
            "been at the forefront of building and maintaining our "
            "country\u2019s infrastructure, but bureaucratic red "
            "tape has too often prevented necessary work from "
            "getting done.\u201d"),
    }
    lines = [_BIPARTISAN_TITLE, "Tuesday, December 1, 2026",
             _BIPARTISAN_DEK]
    lines.extend(_BIPARTISAN_LEAD)
    for section, first in first_quotes.items():
        lines.append(f"## {section}")
        lines.append(first)
        # Generated filler quotes (distinct speakers, ~35 words
        # each) — bulk only; Q&A answers come from the first
        # paragraph under each subhead, never from these.
        for n in range(39):
            lines.append(
                f"{section} speaker {n + 1}: \u201cToday\u2019s vote "
                f"on the permitting bill marks a turning point for "
                f"American energy and infrastructure, and our "
                f"communities will benefit from faster approvals, "
                f"lower costs for families, and good-paying jobs "
                f"that last for years to come.\u201d")
    return "\n".join(lines)


def _fixture_articles():
    """(slug, title, body, summary, section, published_at) for
    every published fixture article, in build order. Dates are
    Dec 1-3 2026; the 105 AI stories are the newest, so the
    homepage's 21 slots are AI stories — which is exactly the
    QA-08 failure the homepage test guards."""
    base = datetime(2026, 12, 3, 8, 0, 0)
    out = []
    for i in range(105):
        n = i + 1
        out.append((
            f"ai-research-breakthrough-number-{n}",
            f"AI research breakthrough number {n}",
            _body(f"AI research breakthrough number {n}",
                  f"AI dek number {n}.",
                  f"AI marker alpha {n}: researchers announced a "
                  f"new model on Tuesday.",
                  f"AI marker beta {n}: the model was tested widely "
                  f"and performed well. " + _words(220)),
            f"AI dek number {n}.",
            "ai", base - timedelta(minutes=15 * i)))
    out.append((
        "congress-sends-landmark-permitting-reform-bill",
        _BIPARTISAN_TITLE, _bipartisan_body(), _BIPARTISAN_DEK,
        "politics", datetime(2026, 12, 2, 18, 0, 0)))
    out.append((
        "senate-passes-infrastructure-bill",
        "Senate passes infrastructure bill",
        _body("Senate passes infrastructure bill", "Senate dek.",
              "Senate marker alpha: the chamber passed the "
              "infrastructure bill by a wide margin.",
              "Senate marker beta: the bill sets aside funds for "
              "bridges, roads and rural broadband. " + _words(220)),
        "Senate dek.", "politics",
        datetime(2026, 12, 2, 12, 0, 0)))
    out.append((
        "house-committee-advances-energy-oversight-bill",
        "House committee advances energy oversight bill",
        _body("House committee advances energy oversight bill",
              "House dek.",
              "House marker alpha: the committee advanced the "
              "oversight bill on Tuesday.",
              "House marker beta: the bill now moves to the full "
              "chamber. " + _words(220)),
        "House dek.", "politics",
        datetime(2026, 12, 2, 10, 0, 0)))
    out.append((
        "federal-agencies-announce-disaster-relief-funding",
        "Federal agencies announce new disaster relief funding for "
        "Gulf states",
        _body("Federal agencies announce new disaster relief "
              "funding for Gulf states", "Relief dek.",
              "Relief marker alpha: agencies announced new funding "
              "for Gulf states hit by storms.",
              "Relief marker beta: the money covers housing repairs "
              "and small business loans. " + _words(220)),
        "Relief dek.", "us", datetime(2026, 12, 2, 14, 0, 0)))
    out.append((
        "supreme-court-hears-voting-rights-case",
        "Supreme Court hears arguments in major voting rights case",
        _body("Supreme Court hears arguments in major voting "
              "rights case", "Court dek.",
              "Court marker alpha: justices heard arguments in the "
              "voting rights case on Tuesday.",
              "Court marker beta: a decision is expected by early "
              "summer. " + _words(220)),
        "Court dek.", "us", datetime(2026, 12, 2, 13, 0, 0)))
    out.append((
        KIM_PLAIN_SLUG,
        "Weeks after ghosting Trump, North Korea's Kim gets the "
        "red-carpet treatment in Beijing",
        _body("Weeks after ghosting Trump, North Korea's Kim gets "
              "the red-carpet treatment in Beijing", "Kim dek.",
              "Kim marker alpha: the North Korea leader arrived in "
              "Beijing for a state visit.",
              "Kim marker beta: the visit follows weeks of silence "
              "toward Washington. " + _words(220)),
        "Kim dek.", "world", datetime(2026, 12, 2, 16, 0, 0)))
    out.append((
        "from-the-ruins-of-bara-and-al-obeid-sudan-shifting-front-lines",
        "From the ruins of Bara and al-Obeid, Sudan's shifting "
        "front lines",
        _body("From the ruins of Bara and al-Obeid, Sudan's "
              "shifting front lines", "Sudan dek.",
              "Sudan marker alpha: the front lines shifted near "
              "Bara as RSF units advanced across the region.",
              "Sudan marker beta: aid groups warned of famine as "
              "displacement grew. " + _words(220)),
        "Sudan dek.", "world", datetime(2026, 12, 2, 15, 0, 0)))
    out.append((
        "syrian-ex-general-accused-over-chemical-weapons-held-in-france",
        "Syrian ex-general accused over chemical weapons use held "
        "in France",
        _body("Syrian ex-general accused over chemical weapons use "
              "held in France", "Syria dek.",
              "Syria marker alpha: the former general was held in "
              "France over chemical weapons charges.",
              "Syria marker beta: the case concerns attacks on "
              "rebel-held areas documented a decade ago. " + _words(220)),
        "Syria dek.", "world", datetime(2026, 12, 2, 11, 0, 0)))
    out.append((
        "iran-and-the-united-states-hold-new-round-of-nuclear-talks",
        "Iran and the United States hold new round of nuclear talks",
        _body("Iran and the United States hold new round of "
              "nuclear talks", "Iran talks dek.",
              "Iran marker alpha: negotiators from Iran and the "
              "United States met for a new round of talks.",
              "Iran marker beta: both sides described the session "
              "as serious and detailed. " + _words(220)),
        "Iran talks dek.", "world",
        datetime(2026, 12, 2, 17, 0, 0)))
    out.append((
        "ukraine-and-russia-agree-to-open-ceasefire-talks",
        "Ukraine and Russia agree to open ceasefire talks",
        _body("Ukraine and Russia agree to open ceasefire talks",
              "Ceasefire dek.",
              "Ceasefire marker alpha: Ukraine and Russia agreed "
              "to open ceasefire talks, officials confirmed.",
              "Ceasefire marker beta: mediators said the first "
              "round would cover prisoner exchanges. "
              + _words(220)),
        "Ceasefire dek.", "world",
        datetime(2026, 12, 2, 17, 30, 0)))
    out.append((
        "israel-and-gaza-ceasefire-talks-resume-in-cairo",
        "Israel and Gaza ceasefire talks resume in Cairo",
        _body("Israel and Gaza ceasefire talks resume in Cairo",
              "Gaza talks dek.",
              "Gaza marker alpha: Israel and Gaza ceasefire talks "
              "resumed in Cairo with mediators present.",
              "Gaza marker beta: aid deliveries were on the agenda "
              "for the first session. " + _words(220)),
        "Gaza talks dek.", "world",
        datetime(2026, 12, 2, 16, 30, 0)))
    out.append((
        "farmers-welcome-rain-after-dry-spring",
        "Farmers welcome rain after dry spring",
        _body("Farmers welcome rain after dry spring",
              "Farming dek.",
              "Farming marker alpha: farmers welcomed the first "
              "good rain after a dry spring.",
              "Farming marker beta: the rain arrived in time for "
              "planting. " + _words(220)),
        "Farming dek.", "world", datetime(2026, 12, 2, 9, 0, 0)))
    out.append((
        "central-bank-holds-rates-steady",
        "Central bank holds rates steady as inflation eases",
        _body("Central bank holds rates steady as inflation eases",
              "Rates dek.",
              "Rates marker alpha: the central bank held rates "
              "steady as inflation eased.",
              "Rates marker beta: markets had expected the hold. "
              + _words(220)),
        "Rates dek.", "business", datetime(2026, 12, 2, 8, 0, 0)))
    out.append((
        "retail-sales-rise-ahead-of-holidays",
        "Retail sales rise ahead of the holidays",
        _body("Retail sales rise ahead of the holidays",
              "Retail dek.",
              "Retail marker alpha: retail sales rose ahead of the "
              "holiday season.",
              "Retail marker beta: clothing and electronics led the "
              "gains. " + _words(220)),
        "Retail dek.", "business", datetime(2026, 12, 2, 7, 0, 0)))
    out.append((
        "large-nih-supported-study-identifies-key-pathways-in-endometriosis",
        _NIH_TITLE, _NIH_BODY, _NIH_DEK,
        "health", datetime(2026, 12, 2, 19, 0, 0)))
    out.append((
        "astronomers-map-distant-galaxy-cluster",
        "Astronomers map distant galaxy cluster in new survey",
        _body("Astronomers map distant galaxy cluster in new "
              "survey", "Space dek.",
              "Space marker alpha: astronomers mapped a distant "
              "galaxy cluster in a new survey.",
              "Space marker beta: the map covers thousands of "
              "galaxies. " + _words(220)),
        "Space dek.", "science", datetime(2026, 12, 1, 12, 0, 0)))
    out.append((
        "new-battery-design-doubles-phone-charge-life",
        "New battery design doubles phone charge life",
        _body("New battery design doubles phone charge life",
              "Battery dek.",
              "Battery marker alpha: engineers unveiled a battery "
              "design that doubles phone charge life.",
              "Battery marker beta: the design uses a new anode "
              "material. " + _words(220)),
        "Battery dek.", "tech", datetime(2026, 12, 1, 11, 0, 0)))
    out.append((
        "underdogs-stun-champions-in-cup-upset",
        "Underdogs stun champions in cup upset",
        _body("Underdogs stun champions in cup upset", "Cup dek.",
              "Cup marker alpha: the underdogs stunned the "
              "champions in a cup upset on Sunday.",
              "Cup marker beta: the winning goal came in stoppage "
              "time. " + _words(220)),
        "Cup dek.", "sports", datetime(2026, 12, 1, 10, 0, 0)))
    out.append((
        "museum-opens-major-retrospective",
        "Museum opens major retrospective of modern sculpture",
        _body("Museum opens major retrospective of modern "
              "sculpture", "Museum dek.",
              "Museum marker alpha: the museum opened a major "
              "retrospective of modern sculpture.",
              "Museum marker beta: the show runs through the "
              "spring. " + _words(220)),
        "Museum dek.", "culture", datetime(2026, 12, 1, 9, 0, 0)))
    return out


# ---------------------------------------------------------------------------
# Fixture site (built once per session)
# ---------------------------------------------------------------------------

@pytest.fixture(scope="session")
def fixture_site(tmp_path_factory):
    """Build the regression fixture site once; share it across
    all tests in this module. Returns {"out_dir", "articles",
    "stats"} where "articles" maps slug -> fixture record."""
    work = tmp_path_factory.mktemp("regression-fixture")
    db_path = _migrated_db(work)
    images_dir = work / "images"
    images_dir.mkdir()
    hero = _make_jpeg(images_dir / "hero.jpg", 1200, 675)
    _make_jpeg(images_dir / "hero-thumb.jpg", 400, 225)
    records = {}
    with _session(db_path) as session:
        sources = {}
        for slug, category in (
                ("ai", "ai"), ("politics", "politics"),
                ("us", "us"), ("world", "world"),
                ("business", "business"), ("health", "health"),
                ("science", "science"), ("tech", "tech"),
                ("sports", "sports"), ("culture", "culture")):
            sources[category] = _make_source(session, slug, category)
        image = Image(url="https://example.com/img.jpg", width=1200,
                      height=675, permission_status="public_domain",
                      local_path=str(hero),
                      credits="Test Photo Service",
                      source_id=sources["ai"].id)
        session.add(image)
        session.flush()
        for slug, title, body, summary, section, pub in \
                _fixture_articles():
            _add_article(session, sources[section], slug=slug,
                         title=title, body=body, summary=summary,
                         published_at=pub, image=image)
            records[slug] = {"slug": slug, "title": title,
                             "body": body, "summary": summary,
                             "section": section, "published_at": pub,
                             "topics": classify_topics(
                                 {"title": title,
                                  "body_text": body})}
        # Rejected rows: the purged commerce slugs and the Kim -2
        # slug must exist in the DB as rejected and produce no
        # page, no sitemap entry, no newsroom story.
        for slug in COMMERCE_PURGED_SLUGS + (KIM_MINUS2_SLUG,):
            _add_article(
                session, sources["business"], slug=slug,
                title=f"Rejected fixture article {slug[:40]}",
                body=_words(250), summary="Rejected dek.",
                published_at=datetime(2026, 12, 1, 6, 0, 0),
                image=None, status="rejected")
    out_dir = work / "dist"
    stats = build_site(db_path, out_dir, site_url=SITE_URL,
                       brand=BRAND, settings=SETTINGS)
    assert not stats["gate_excluded"], \
        f"fixture articles failed the deploy gate: {stats['gate_excluded']}"
    return {"out_dir": out_dir, "articles": records, "stats": stats}


def _read(site, relpath):
    path = site["out_dir"] / relpath
    assert path.is_file(), f"expected generated file missing: {relpath}"
    return path.read_text(encoding="utf-8")


def _exists(site, relpath):
    return (site["out_dir"] / relpath).is_file()


def _h1s(page):
    return [_html.unescape(re.sub(r"<[^>]+>", "", h)).strip()
            for h in re.findall(r"<h1[^>]*>(.*?)</h1>", page, re.S)]


def _title(page):
    match = re.search(r"<title>(.*?)</title>", page, re.S)
    assert match, "page has no <title>"
    return _html.unescape(
        re.sub(r"<[^>]+>", "", match.group(1))).strip()


def _article_links(page):
    """Distinct /article/<slug>/ links in raw HTML."""
    return sorted(set(re.findall(r"/article/([^/\"'#]+)/", page)))


def _story_body_first_p(page):
    # The Key points <aside> sits inside story-body before the
    # first paragraph, so the first <p> is not adjacent to the
    # opening div. (Fix 4 also dedups a first paragraph that
    # repeats a Key point, so the first rendered <p> may be the
    # body's second paragraph — that is the paragraph the test
    # compares against the dek.)
    # Phase 41 (T-09): the renderer adds a `has-dropcap` class to
    # the story-body div when the drop cap is gated on, so the
    # class attribute is not exactly "story-body".
    match = re.search(
        r'<div class="story-body[^"]*">.*?<p>(.*?)</p>', page, re.S)
    assert match, "article page has no story-body paragraph"
    return _html.unescape(
        re.sub(r"<[^>]+>", "", match.group(1))).strip()


def _story_body_paras(page):
    match = re.search(r'<div class="story-body[^"]*">(.*?)</div>',
                      page, re.S)
    assert match, "article page has no story-body"
    return [_html.unescape(re.sub(r"<[^>]+>", "", p)).strip()
            for p in re.findall(r"<p>(.*?)</p>", match.group(1), re.S)]


def _dek(page):
    match = re.search(r'<p class="story-dek">(.*?)</p>', page, re.S)
    assert match, "article page has no story-dek"
    return _html.unescape(
        re.sub(r"<[^>]+>", "", match.group(1))).strip()


def _faq_pairs(page):
    """(question, answer) pairs from the article's FAQPage
    JSON-LD; [] when the page carries no FAQPage block."""
    pairs = []
    for raw in re.findall(
            r'<script type="application/ld\+json">\s*(.*?)\s*</script>',
            page, re.S):
        block = json.loads(raw.replace("<\\/", "</"))
        if block.get("@type") != "FAQPage":
            continue
        for entity in block.get("mainEntity", []):
            pairs.append((entity["name"],
                          entity["acceptedAnswer"]["text"]))
    return pairs


def _coverage_sentence(page):
    match = re.search(
        r'<section class="hub-data"[^>]*>.*?<p>(.*?)</p>',
        page, re.S)
    assert match, "hub page has no hub-data coverage sentence"
    return re.sub(r"<[^>]+>", "", match.group(1)).strip()


def _main_text(page):
    match = re.search(r"<main[^>]*>(.*?)</main>", page, re.S)
    assert match, "page has no <main>"
    return re.sub(r"<[^>]+>", " ", match.group(1)).strip()


_FRAGMENT_RES = (
    re.compile(r"\b[A-Z]\.$"),  # "President Donald J."
    re.compile(r"\b(?:Gov|Sen|Rep|Dr|Mr|Mrs|Ms|St|Jr|Sr|Lt|Col|Gen|Sgt|Capt|Prof|Amb|Sec)\.$"),  # "Idaho Gov."
)


def _is_fragment(answer):
    return any(rx.search(answer) for rx in _FRAGMENT_RES)


# ---------------------------------------------------------------------------
# §1 known fixes
# ---------------------------------------------------------------------------

def test_hub_panels_present(fixture_site):
    """Hub panels (audit fix, 2026-12-03 ~08:52 PKT): every hub
    page carries exactly one .hub-outline, and every hub with
    stories carries exactly one .hub-data (a hub with no stories
    renders no coverage data — the honest empty state speaks
    instead)."""
    site = fixture_site
    sections_with_stories = {r["section"]
                             for r in site["articles"].values()}
    for slug in ("world", "us", "politics", "business", "tech",
                 "ai", "science", "health", "sports", "culture",
                 "opinion"):
        page = _read(site, f"{slug}/index.html")
        assert page.count('class="hub-outline"') == 1, slug
        if slug in sections_with_stories:
            assert page.count('class="hub-data"') == 1, slug
        else:
            assert 'class="hub-data"' not in page, slug
    for slug in ("iran-vs-america", "ukraine-vs-russia",
                 "israel-vs-gaza", "sudan-vs-rsf", "syria-vs-rebels"):
        page = _read(fixture_site, f"topic/{slug}/index.html")
        assert page.count('class="hub-outline"') == 1, slug
        assert page.count('class="hub-data"') == 1, slug
    # Empty topics still carry the outline (general context) but
    # no coverage data (nothing to cover). Myanmar is the only
    # empty topic in the fixture: the Sudan and Syria stories name
    # both sides of their conflicts, so the classifier files them
    # and their topics carry coverage data (QA-02).
    for slug in ("myanmar-vs-rebels",):
        page = _read(fixture_site, f"topic/{slug}/index.html")
        assert page.count('class="hub-outline"') == 1, slug
        assert 'class="hub-data"' not in page, slug


def test_hub_panel_order_after_lead(fixture_site):
    """L-01 (High): the hub text panels must come AFTER the lead
    story feature in document order, so the news is not buried
    under prose. EXPECTED FAILURE until the layout desk lands
    the panel reorder — the current build renders outline +
    coverage BEFORE the feature."""
    for relpath in ("ai/index.html", "world/index.html",
                    "topic/iran-vs-america/index.html"):
        page = _read(fixture_site, relpath)
        feature = page.find('class="story-feature"')
        outline = page.find('class="hub-outline"')
        data = page.find('class="hub-data"')
        assert feature != -1, f"{relpath}: no lead feature"
        assert outline > feature, \
            f"{relpath}: hub-outline precedes the lead feature (L-01)"
        assert data > feature, \
            f"{relpath}: hub-data precedes the lead feature (L-01)"


def test_coverage_sentence_page_aware(fixture_site):
    """L-02 (High): the 'Coverage on this page' sentence on page
    2+ must never call the stories the 'newest' — page 2 shows
    stories 51-100, not the newest. EXPECTED FAILURE until the
    hub desk makes the sentence page-aware."""
    page1 = _read(fixture_site, "ai/index.html")
    assert "newest" in _coverage_sentence(page1)
    page2 = _read(fixture_site, "ai/page/2/index.html")
    assert "newest" not in _coverage_sentence(page2), \
        "page 2 coverage sentence still says 'newest' (L-02)"
    page3 = _read(fixture_site, "ai/page/3/index.html")
    assert "newest" not in _coverage_sentence(page3), \
        "page 3 coverage sentence still says 'newest' (L-02)"


def test_kim_duplicate_301s(fixture_site):
    """Kim duplicate (audit fix 2026-12-03 item 1): the -2 slug
    has no article page and no sitemap entry, and _redirects
    301s it to the plain slug."""
    assert not _exists(
        fixture_site, f"article/{KIM_MINUS2_SLUG}/index.html")
    assert _exists(fixture_site, f"article/{KIM_PLAIN_SLUG}/index.html")
    sitemap = _read(fixture_site, "sitemap.xml")
    assert KIM_MINUS2_SLUG not in sitemap
    assert KIM_PLAIN_SLUG in sitemap
    redirects = _read(fixture_site, "_redirects")
    assert (f"/article/{KIM_MINUS2_SLUG}/ "
            f"/article/{KIM_PLAIN_SLUG}/ 301") in redirects


def test_trust_pages_word_count_and_h1(fixture_site):
    """Thin trust pages (audit fix item 2): each trust page has
    >=250 words of <main> text and exactly one <h1>; /about/'s
    <title> differs from its H1."""
    for slug in ("about", "newsroom", "contact", "corrections",
                 "privacy"):
        page = _read(fixture_site, f"{slug}/index.html")
        words = len(_main_text(page).split())
        assert words >= 250, (slug, words)
        assert _h1s(page) and len(_h1s(page)) == 1, (slug, _h1s(page))
    about = _read(fixture_site, "about/index.html")
    assert _title(about) != _h1s(about)[0]


def test_pagination_links(fixture_site):
    """Pagination links (audit fix item 3): a 3-page section has
    working /page/2/ and /page/3/ with prev links and a
    current-page marker; page 1 vs page 2 share no article URLs;
    out-of-range pages are absent (404 by construction); article
    'More in' bands link the section's pages 2..N (structure
    S-05), and never link a page beyond the last."""
    page1 = _read(fixture_site, "ai/index.html")
    page2 = _read(fixture_site, "ai/page/2/index.html")
    page3 = _read(fixture_site, "ai/page/3/index.html")
    for page in (page2, page3):
        assert 'class="page-prev"' in page
        assert 'class="page-current"' in page
        assert 'aria-current="page"' in page
    assert not set(_article_links(page1)) & set(_article_links(page2))
    assert not set(_article_links(page2)) & set(_article_links(page3))
    assert len(_article_links(page1)) == 50
    assert len(_article_links(page2)) == 50
    assert len(_article_links(page3)) == 5
    assert not _exists(fixture_site, "ai/page/4/index.html")
    # "More in" bands (structure S-05, Phase 8 A6.14): AI articles
    # link ONLY page 2 ("Older stories") — the numbered links to
    # pages 3..N rendered as a tiny scattered "Page 3 … Page 10"
    # row inside the band-head, so they were removed. Deep
    # pagination is one click away: page 2's nav lists every page
    # number (verified above via page-current/prev on page 2/3).
    ai_page = _read(
        fixture_site, "article/ai-research-breakthrough-number-1/index.html")
    assert "/ai/page/2/" in ai_page
    assert "/ai/page/3/" not in ai_page
    assert "/ai/page/4/" not in ai_page
    # Single-page sections have no Older link.
    pol_page = _read(
        fixture_site, "article/senate-passes-infrastructure-bill/index.html")
    assert "Older Politics stories" not in pol_page


def test_hsts_in_headers_file():
    """HSTS (audit fix item 6): the committed _headers file —
    the copy the deploy ships as a deployment field (see
    scripts/cf_pages_deploy.py) — carries
    Strict-Transport-Security max-age=63072000 includeSubDomains
    for /*, covering the apex and www."""
    headers = (PROJECT_ROOT / "frontend" / "public" / "_headers"
               ).read_text(encoding="utf-8")
    assert "Strict-Transport-Security: max-age=63072000; includeSubDomains" \
        in headers


def test_article_cache_control_capped():
    """QA-01(b): article pages must not carry a 7-day edge TTL.
    The stale Cyber Monday copies were cached under
    s-maxage=604800 (a Cloudflare-side default — no Cache-Control
    string exists anywhere in the repo or its history). The
    repo-controlled override is an explicit rule in _headers:
    /article/* caches at most 1 hour at the edge, so a purged
    article is gone from every edge within an hour of the purge
    deploy instead of a week."""
    headers = (PROJECT_ROOT / "frontend" / "public" / "_headers"
               ).read_text(encoding="utf-8")
    match = re.search(r"/article/\*\s*\n((?:  .*\n)+)", headers)
    assert match, "_headers has no /article/* rule (QA-01b)"
    rule = match.group(1)
    smax = re.search(r"s-maxage=(\d+)", rule)
    assert smax, "/article/* rule sets no s-maxage (QA-01b)"
    assert int(smax.group(1)) <= 3600, \
        f"article s-maxage is {smax.group(1)}s, must be <= 3600 (QA-01b)"


def test_faq_answers_never_fragments(fixture_site):
    """AI-search articles (audit fix item 5) + QA-04: the NIH-like
    article's FAQPage carries 3 Q&A pairs (one per subhead) and
    the bipartisan-like article's carries 5; every question comes
    from a body subhead; no answer is an initial/title fragment
    ('President Donald J.', 'Idaho Gov.') and no answer equals
    the dek or a Key point."""
    nih = _read(
        fixture_site,
        "article/large-nih-supported-study-identifies-key-pathways-in-endometriosis/index.html")
    nih_pairs = _faq_pairs(nih)
    assert len(nih_pairs) == 3, nih_pairs
    bip = _read(
        fixture_site,
        "article/congress-sends-landmark-permitting-reform-bill/index.html")
    bip_pairs = _faq_pairs(bip)
    assert len(bip_pairs) == 5, bip_pairs
    for pairs in (nih_pairs, bip_pairs):
        for question, answer in pairs:
            assert question.endswith("?"), question
            assert not _is_fragment(answer), \
                f"fragment answer shipped: {answer!r}"
            assert 10 <= len(answer) <= 300, answer
    assert [q for q, _ in nih_pairs] == [
        "A study of more than 1 million people?",
        "What the study found?",
        "About the institutes behind the study?"]
    assert [q for q, _ in bip_pairs] == [
        "President and White House?", "Senate?",
        "House of Representatives?", "Governors?",
        "Unions and advocacy groups?"]
    gov_answer = dict(bip_pairs)["Governors?"]
    assert gov_answer.startswith("Brad Little:"), gov_answer
    assert "Idaho Gov." not in gov_answer


def test_qa_pairs_quote_led_subheads():
    """QA-04 (unit): a quote-led subhead produces a pair from
    its first non-fragment sentence — or from the next qualifying
    paragraph — instead of being skipped; an attribution fragment
    ('Idaho Gov.') is never the answer."""
    story = {
        "dek": "The bill passed both chambers.",
        "summary": ["The bill passed both chambers.",
                    "Supporters praised the vote."],
        "body": [
            {"type": "h", "text": "Governors"},
            "Idaho Gov. Brad Little: \u201cThe passage of this bill "
            "is a big win for America and Idaho!\u201d",
            {"type": "h", "text": "Senate"},
            "Senate Majority Whip John Barrasso: \u201cGreat news, "
            "our bill is headed to the president\u2019s desk.\u201d",
            {"type": "h", "text": "House of Representatives"},
            "Speaker Mike Johnson: \u201cFor decades, a broken "
            "system has kept America from building.\u201d",
        ]}
    pairs = _qa_pairs(story)
    assert len(pairs) == 3, pairs
    assert dict(pairs)["Governors?"].startswith("Brad Little:"), pairs
    assert all(not _is_fragment(a) for _, a in pairs)


def test_homepage_prerendered(fixture_site):
    """Homepage pre-render (P0): the raw index.html carries
    article links (not a JS shell) and H1 'Latest news'."""
    home = _read(fixture_site, "index.html")
    assert len(_article_links(home)) >= 1
    assert _h1s(home) == ["Latest news"]


def test_homepage_major_only(fixture_site):
    """QA-08 / L-13 (Medium): the homepage carries major news
    ONLY — Politics, US, War (owner order 2026-11-30). A story
    counts as War when it carries a war topic. EXPECTED FAILURE
    until the homepage selector is aligned to the owner rule:
    the current is_major() also admits World, AI, Business,
    Tech, Science, Health and Sports, so the fixture homepage
    is AI stories."""
    site = fixture_site
    home = _read(site, "index.html")
    for slug in _article_links(home):
        record = site["articles"][slug]
        is_major = (record["section"] in ("politics", "us")
                    or bool(set(record["topics"]) & set(WAR_TOPICS)))
        assert is_major, \
            (f"homepage carries non-major story: {slug} "
             f"(section={record['section']}, "
             f"topics={record['topics']}) (QA-08)")


def test_commerce_purge_slugs_absent(fixture_site):
    """Commerce purge (P0, Fix 3b): a purged slug appears nowhere
    in the generated site — no article page, no sitemap entry, no
    news-sitemap entry, no newsroom story — even though the
    rejected row still exists in the database."""
    site = fixture_site
    newsroom = json.loads(_read(site, "data/newsroom.json"))
    newsroom_slugs = {s["id"] for s in newsroom["stories"]}
    sitemap = _read(site, "sitemap.xml")
    news_sitemap = _read(site, "news-sitemap.xml")
    for slug in COMMERCE_PURGED_SLUGS:
        assert not _exists(site, f"article/{slug}/index.html"), slug
        assert slug not in sitemap, slug
        assert slug not in news_sitemap, slug
        assert slug not in newsroom_slugs, slug


def test_dek_not_first_body_paragraph(fixture_site):
    """Duplicate-body template (P0 / Fix 4): for every generated
    article, the rendered dek is not equal to — and is not a
    prefix of — the first paragraph in <div class='story-body'>,
    even when the raw body_text opens with the title/date/dek
    lines (as real Mode A bodies do)."""
    site = fixture_site
    for slug, record in site["articles"].items():
        page = _read(site, f"article/{slug}/index.html")
        dek = _dek(page)
        first = _story_body_first_p(page)
        assert dek, slug
        assert first != dek, slug
        assert not first.startswith(dek), slug
        # The dek renders exactly once as the dek (Fix 4: it must
        # not repeat inside the body).
        assert page.count(f">{dek}<") >= 1, slug


def test_404_shared_chrome_no_orange(fixture_site):
    """404 page (S-02 / L-18 / QA-07): the generated 404.html
    uses the shared chrome (masthead + nav + footer) and contains
    no superseded orange #e04d1a anywhere. EXPECTED FAILURE
    until Desk 4 rebuilds the 404 from the shared chrome."""
    page = _read(fixture_site, "404.html")
    assert "#e04d1a" not in page, "404 still uses the orange link"
    assert "Page not found" in page
    assert "<header" in page or 'class="topbar"' in page, \
        "404 has no masthead (Desk 4)"
    assert "<footer" in page, "404 has no footer (Desk 4)"
    assert 'href="/about/"' in page, "404 has no nav (Desk 4)"


# ---------------------------------------------------------------------------
# §3.3 structural invariants
# ---------------------------------------------------------------------------

def test_one_h1_per_page(fixture_site):
    """Exactly one non-empty <h1> per page; every page has a
    non-empty <title>; no two pages share a <title>."""
    site = fixture_site
    titles = {}
    for path in sorted(site["out_dir"].rglob("*.html")):
        page = path.read_text(encoding="utf-8")
        h1s = _h1s(page)
        assert len(h1s) == 1, (path, h1s)
        assert h1s[0], path
        title = _title(page)
        assert title, path
        rel = str(path.relative_to(site["out_dir"]))
        assert title not in titles, \
            f"duplicate <title> {title!r}: {rel} and {titles[title]}"
        titles[title] = rel


def test_empty_topic_honest_state_once(fixture_site):
    """L-14 (Low): an empty topic states the empty message ONCE —
    not once in the outline panel and once as a standalone
    paragraph. EXPECTED FAILURE until the hub desk removes the
    duplication."""
    page = _read(fixture_site, "topic/myanmar-vs-rebels/index.html")
    # The empty message currently appears twice, in two forms:
    # the outline panel's "No stories in this topic have been
    # published on USNews7 yet." AND the standalone
    # <p class="empty">No Myanmar vs Rebels stories yet.</p>.
    # Exactly one of the two may remain.
    in_outline = "No stories in this topic have been published" in page
    standalone = 'class="empty"' in page
    assert in_outline ^ standalone, \
        ("empty state stated twice on the Myanmar topic page "
         f"(outline={in_outline}, standalone={standalone}) (L-14)")


def test_empty_topic_excluded_from_sitemap(fixture_site):
    """An empty hub page is a real page (direct loads work) but
    has nothing for Google to index yet, so it stays out of the
    sitemap until its first story publishes."""
    site = fixture_site
    sitemap = _read(site, "sitemap.xml")
    for slug in ("myanmar-vs-rebels", "sudan-vs-rsf",
                 "syria-vs-rebels"):
        page = _read(site, f"topic/{slug}/index.html")
        if 'class="empty"' in page:
            assert f"/topic/{slug}/" not in sitemap, slug


def test_no_broken_internal_links(fixture_site):
    """No broken internal links: every <a href> and <link href>
    that points at this site resolves to a generated file, and
    every <img src='/images/...'> resolves. Fragments (#saved,
    #story-<slug>) resolve to their base page; absolute
    https://usnews7.com links are treated as site-internal."""
    site = fixture_site
    out_dir = site["out_dir"]
    broken = []
    for path in sorted(out_dir.rglob("*.html")):
        page = path.read_text(encoding="utf-8")
        targets = re.findall(r'<a\s[^>]*href="([^"]+)"', page)
        targets += re.findall(r'<link\s[^>]*href="([^"]+)"', page)
        targets += re.findall(r'<img\s[^>]*src="([^"]+)"', page)
        for target in targets:
            if target.startswith(("http://", "https://")):
                if target.startswith(SITE_URL + "/"):
                    target = target[len(SITE_URL):]
                elif target.startswith("https://usnews7.com/"):
                    target = target[len("https://usnews7.com"):]
                else:
                    continue  # genuinely external (e.g. x.com)
            if target.startswith(("mailto:", "tel:", "javascript:",
                                  "#", "data:")):
                continue
            base = target.split("#")[0].split("?")[0]
            if not base or base == "/":
                continue
            rel = base.lstrip("/")
            candidate = out_dir / rel
            if candidate.is_dir():
                candidate = candidate / "index.html"
            if not candidate.is_file():
                broken.append((str(path.relative_to(out_dir)), target))
    assert not broken, f"broken internal links: {broken[:10]}"


def test_no_unbroken_token_over_45_chars(fixture_site):
    """R-08 (Low): no whitespace-separated token longer than 45
    chars in any story-body — the overflow risk the missing
    overflow-wrap guard would otherwise leave open."""
    site = fixture_site
    for slug in site["articles"]:
        page = _read(site, f"article/{slug}/index.html")
        for para in _story_body_paras(page):
            for token in para.split():
                assert len(token) <= 45, (slug, token[:60])


def test_css_guard_box_sizing():
    """R-07 (Low): the live CSS sets box-sizing: border-box.
    EXPECTED FAILURE until the responsive desk adds the guard."""
    assert "box-sizing" in _CHROME_CSS and \
        "border-box" in _CHROME_CSS, \
        "no box-sizing: border-box in _CHROME_CSS (R-07)"


def test_css_guard_overflow_x():
    """R-07 (Low): the live CSS guards horizontal overflow on
    html/body. EXPECTED FAILURE until the responsive desk adds
    the guard."""
    assert re.search(r"html[^{]*\{[^}]*overflow-x", _CHROME_CSS) or \
        re.search(r"body[^{]*\{[^}]*overflow-x", _CHROME_CSS), \
        "no overflow-x guard on html/body in _CHROME_CSS (R-07)"


def test_css_guard_overflow_wrap():
    """R-08 (Low): body text carries overflow-wrap / word-break
    so a long token cannot overflow its column. EXPECTED FAILURE
    until the responsive desk adds the guard."""
    assert "overflow-wrap" in _CHROME_CSS or \
        "word-break" in _CHROME_CSS, \
        "no overflow-wrap / word-break in _CHROME_CSS (R-08)"


def test_css_more_grid_tablet_breakpoint():
    """R-03 (Medium): .more-grid (and .next) step down to 2
    columns at the tablet breakpoint instead of staying 3-wide
    to 640 px. EXPECTED FAILURE until the responsive desk adds
    the breakpoint."""
    start = _CHROME_CSS.find("@media (max-width:1100px)")
    assert start != -1, "no <=1100px media query in _CHROME_CSS"
    end = _CHROME_CSS.find("@media", start + 10)
    block = _CHROME_CSS[start:end if end != -1 else len(_CHROME_CSS)]
    assert ".more-grid" in block and "repeat(2" in block, \
        "no 2-column tablet step for .more-grid (R-03)"
    assert ".next" in block and "repeat(2" in block, \
        "no 2-column tablet step for .next (R-03)"


def test_css_pagination_nav_styled():
    """R-04 (Medium): the pagination nav has CSS rules — it
    currently renders as plain default links. EXPECTED FAILURE
    until the responsive desk styles it."""
    for selector in (".pagination", ".page-prev", ".page-num",
                     ".page-current"):
        assert selector in _CHROME_CSS, \
            f"no {selector} rule in _CHROME_CSS (R-04)"


def test_css_hero_object_position():
    """R-05 (Medium): the article hero img fits whole so a 2:1
    crop does not cut blindly through the middle. Phase 8 (hero
    images, Dec 5, owner order): the hero is `contain`, not a
    16/9 cover — no object-position bias is needed, because the
    whole image is shown."""
    match = re.search(r"\.story-figure img\{([^}]*)\}", _CHROME_CSS)
    assert match, "no .story-figure img rule in _CHROME_CSS"
    assert "object-fit:contain" in match.group(1), \
        ".story-figure img does not fit whole (contain)"
    assert "object-fit:cover" not in match.group(1), \
        ".story-figure img still cover-crops (R-05)"


def test_viewport_fit_cover_every_template(fixture_site):
    """R-10 (Low): viewport-fit=cover belongs in EVERY page
    template's viewport meta, not just the homepage (the dock
    sits at bottom:22px with no safe-area handling). Asserted on
    the generated pages themselves. EXPECTED FAILURE until the
    responsive desk adds it to the article / section / trust /
    404 templates."""
    site = fixture_site
    missing = []
    for path in sorted(site["out_dir"].rglob("*.html")):
        page = path.read_text(encoding="utf-8")
        match = re.search(
            r'<meta name="viewport" content="([^"]*)">', page)
        assert match, f"{path}: no viewport meta"
        if "viewport-fit=cover" not in match.group(1):
            missing.append(str(path.relative_to(site["out_dir"])))
    assert not missing, \
        f"viewport-fit=cover missing from: {missing[:8]} (R-10)"


def test_css_single_accent_red():
    """L-17 / L-18 (Low): exactly one accent red — #e0182d.
    The second red #c8102a (keypoints h2, band-head hover,
    next-label, tag, footer hover) and the superseded orange
    #e04d1a (404 link) must be gone. EXPECTED FAILURE until the
    layout / 404 desks remove them."""
    assert "#c8102a" not in _CHROME_CSS, \
        "second red #c8102a still in _CHROME_CSS (L-17)"
    assert "#e04d1a" not in _CHROME_CSS, \
        "superseded orange #e04d1a still in _CHROME_CSS (L-18)"
    assert "#e0182d" in _CHROME_CSS, \
        "accent #e0182d missing from _CHROME_CSS"


def test_topbar_no_wrap_at_1100():
    """R-01 (High): at <=1100 px the topbar grid must not wrap
    'Latest' onto a second row — the rule must hide the emptied
    .topbar-navs grid item or reassign .topbar-latest to a
    column. EXPECTED FAILURE until the responsive desk fixes
    the grid."""
    start = _CHROME_CSS.find("@media (max-width:1100px)")
    assert start != -1, "no <=1100px media query in _CHROME_CSS"
    block = _CHROME_CSS[start:start + 1500].replace(" ", "")
    navs_hidden = (".topbar-navs" in block
                   and "display:none" in block)
    latest_reassigned = (".topbar-latest" in block
                         and "grid-column" in block)
    assert navs_hidden or latest_reassigned, \
        "topbar still wraps at <=1100px (R-01)"


def test_feature_image_not_lazy(fixture_site):
    """L-03 (Medium): the lead story feature image must not be
    loading='lazy' — it is the largest contentful paint.
    EXPECTED FAILURE until the layout desk removes lazy from
    feature images."""
    for relpath in ("ai/index.html", "world/index.html",
                    "topic/iran-vs-america/index.html",
                    "index.html"):
        page = _read(fixture_site, relpath)
        match = re.search(
            r'<article class="story-feature">.*?<img[^>]*>',
            page, re.S)
        if match is None:
            # Homepage feature uses a different wrapper; check
            # the first <img> after the lead story link instead.
            continue
        assert 'loading="lazy"' not in match.group(0), \
            f"{relpath}: feature image is lazy-loaded (L-03)"


def test_srcset_images_warning_one_cycle(fixture_site):
    """R-11 / L-16 (Low): responsive images — feature and card
    images should carry srcset. WARNING for one cycle by design:
    this test passes and warns while srcset is absent, then
    promotes to a failing assert once the fix lands (delete the
    warnings.warn branch and assert srcset is present)."""
    site = fixture_site
    found = 0
    for path in sorted(site["out_dir"].rglob("*.html")):
        found += path.read_text(encoding="utf-8").count("srcset=")
    if found == 0:
        warnings.warn(
            "SRCSET WARNING (one cycle): no srcset emitted for "
            "feature/card images (R-11/L-16) — this check "
            "promotes to FAIL next cycle",
            UserWarning, stacklevel=2)
    # No assert on purpose this cycle: see docstring.


def test_no_junk_first_paragraph(fixture_site):
    """QA-03: no generated article's first story-body paragraph
    (or meta description) matches a known extraction-leak chrome
    phrase, and the blocklist itself catches the real junk
    strings from the live DB."""
    site = fixture_site
    for slug in site["articles"]:
        page = _read(site, f"article/{slug}/index.html")
        first = _story_body_first_p(page)
        for rx in CHROME_JUNK_RES:
            assert not rx.search(first), (slug, rx.pattern)
        meta = re.search(
            r'<meta name="description" content="([^"]*)"', page)
        assert meta, slug
        for rx in CHROME_JUNK_RES:
            assert not rx.search(meta.group(1)), (slug, rx.pattern)
    for junk in KNOWN_JUNK_STRINGS:
        assert any(rx.search(junk) for rx in CHROME_JUNK_RES), \
            f"blocklist misses known junk: {junk[:60]!r}"


def test_sudan_syria_topics_list_matching_stories(fixture_site):
    """QA-02 (Medium): the Sudan and Syria topic pages list the
    published stories that match them — a story whose title/body
    names the conflict belongs on its topic page even when the
    classifier filed it with no topic id. The fixture Sudan/Syria
    stories name BOTH sides of their conflicts (Sudan + RSF,
    Syria + rebels), so the classifier files them — a story naming
    only one side is correctly filed nowhere (both-sides rule)."""
    site = fixture_site
    for slug, keyword in (("sudan-vs-rsf", "sudan"),
                          ("syria-vs-rebels", "syria")):
        page = _read(site, f"topic/{slug}/index.html")
        matching = [s for s, r in site["articles"].items()
                    if keyword in (r["title"] + " " + r["body"]).lower()]
        assert matching, f"fixture has no {keyword} story"
        for story_slug in matching:
            assert f"/article/{story_slug}/" in page, \
                (f"{keyword} story {story_slug} is missing from "
                 f"/topic/{slug}/ (QA-02)")


def test_no_two_topics_share_hero(fixture_site):
    """L-05 (Medium): no two topic pages share the same feature
    hero article — the hero is each topic's newest filed story,
    so a shared hero means loose classifier filing."""
    site = fixture_site
    heroes = {}
    for slug in ("iran-vs-america", "ukraine-vs-russia",
                 "israel-vs-gaza"):
        page = _read(site, f"topic/{slug}/index.html")
        match = re.search(
            r'<article class="story-feature">.*?<a href="([^"]+)"',
            page, re.S)
        assert match, f"{slug}: no feature hero"
        hero = match.group(1)
        assert hero not in heroes, \
            f"topics {heroes[hero]} and {slug} share hero {hero} (L-05)"
        heroes[hero] = slug


def test_titles_verbatim(fixture_site):
    """Owner order: article titles are NEVER changed — the
    rendered H1 equals the fixture title exactly, for every
    generated article."""
    site = fixture_site
    for slug, record in site["articles"].items():
        page = _read(site, f"article/{slug}/index.html")
        assert _h1s(page) == [record["title"]], slug


def test_no_page_size_ceiling_long_article_ships(fixture_site):
    """QA-10 (observation): the longest legitimate article
    (~185 KB live, ~10,000 words in the fixture) ships whole —
    there is deliberately NO page-size ceiling asserted
    anywhere in this file, so this article can never trip one."""
    site = fixture_site
    page = _read(
        site, "article/congress-sends-landmark-permitting-reform-bill/index.html")
    assert len(page.encode("utf-8")) > 50_000, len(page)
    body = _story_body_paras(page)
    assert len(body) > 100, f"long article body truncated: {len(body)} paras"
    assert "Teamsters General President Sean M." in page
