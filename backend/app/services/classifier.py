"""Deterministic article categorisation (Phase 16).

Files each published article into its menu section and, separately,
into war/conflict topics. Nothing here guesses in a way that changes
facts:

* The article's own feed/category metadata is used first — the RSS
  item's categories, then the source's category. A metadata value
  that maps to a real section wins outright.
* Only when the metadata says nothing usable (``world``,
  ``general``, unknown) do deterministic content signals decide:
  keyword phrases in the headline and body, matched on word
  boundaries, scored (strong 2, weak 1, threshold 2). Ties resolve
  to the earlier section in ``SECTION_PRIORITY``.
* AI is a beat, not a bucket: an article unambiguously about AI
  (a distinctive AI term, or "AI" in the headline) files under
  the AI section even when its feed bucket says Technology —
  "technology" is a broad bucket and AI is the specific beat the
  owner carved out (Phase 31, 2026-12-02; see
  :func:`_ai_override`). A bare "ai" in the body alone does not
  trigger it: too many tech stories merely mention AI in passing.
* An article that fits no section stays in World. A topic is
  attached only when the headline/body names BOTH sides of the
  conflict.

Pure functions over plain dicts (``category``, ``feed_categories``,
``title``, ``summary``, ``body_text``, ``independent_summary``) so
they are unit-testable without a database.
"""

from __future__ import annotations

import re

# ---------------------------------------------------------------------------
# Sections
# ---------------------------------------------------------------------------

#: Sections in menu order (BBC News order, adapted: World first, then
#: the home-country section U.S. — BBC puts World before UK — then
#: Business, Tech, AI, Science, Health, Sports, Politics, Culture,
#: Opinion). ``world`` is the fallback, so it is last in the
#: tie-break priority but first in the menu.
SECTIONS = (
    "world",
    "us",
    "politics",
    "business",
    "tech",
    "ai",
    "science",
    "health",
    "sports",
    "culture",
    "opinion",
)

#: Tie-break order when two sections score equally: the earlier
#: section wins. World is the fallback and never wins a tie. AI
#: sits before Tech so an AI story that also names a tech company
#: files under AI, not Tech.
SECTION_PRIORITY = (
    "sports",
    "politics",
    "business",
    "ai",
    "tech",
    "science",
    "health",
    "us",
    "culture",
    "opinion",
)

#: Feed/source category value -> section. Values that carry no
#: section information (world, general, news, empty) map to None and
#: fall through to the content signals.
_METADATA_SECTION = {
    "ai": "ai",
    "artificial intelligence": "ai",
    "sports": "sports",
    "sport": "sports",
    "politics": "politics",
    "political": "politics",
    "business": "business",
    "economy": "business",
    "finance": "business",
    "financial": "business",
    "markets": "business",
    "technology": "tech",
    "tech": "tech",
    "science": "science",
    "health": "health",
    "us": "us",
    "usa": "us",
    "united states": "us",
    "america": "us",
    "culture": "culture",
    "entertainment": "culture",
    "arts": "culture",
    "opinion": "opinion",
}

#: Minimum score for a content-signal section to win.
_THRESHOLD = 2
_STRONG = 2
_WEAK = 1

#: Distinctive phrases/words: one hit is enough (score 2).
STRONG_KEYWORDS: dict[str, tuple[str, ...]] = {
    "sports": (
        "football", "soccer", "cricket", "rugby", "tennis",
        "basketball", "baseball", "hockey", "golf", "boxer", "boxing",
        "formula 1", "grand prix", "premier league",
        "champions league", "world cup", "olympics", "olympic",
        "wimbledon", "nfl", "nba", "uefa", "fifa", "wwe", "motogp",
        "snooker", "badminton", "wrestler", "wrestling",
        "championship", "player ratings", "penalty shootout",
        "hat-trick", "cup final", "semi-final", "quarter-final",
        "test match", "handball", "series win", "series victory",
        "series decider", "title race",
    ),
    "politics": (
        "election", "elections", "parliament", "senate", "congress",
        "minister", "prime minister", "president", "presidential",
        "vote", "votes", "voting", "ballot", "ballots", "voters",
        "coalition", "far right", "far-right", "conservative",
        "labour", "democrat", "democrats", "republican", "republicans",
        "referendum", "cabinet", "chancellor", "governor", "mayor",
        "general election", "by-election", "government",
        "house of representatives", "supreme court",
        "attorney general", "mayoralty", "tory", "tories",
    ),
    "business": (
        "stock market", "interest rates", "inflation", "gdp",
        "unemployment", "shares", "share price", "earnings",
        "revenue", "profit", "central bank", "federal reserve",
        "economy", "economic", "trade war", "tariff", "tariffs",
        "nasdaq", "ftse", "dow jones", "startup", "start-up", "ipo",
        "merger", "acquisition", "bankruptcy", "recession",
        "mortgage", "pension", "pensions", "tax",
    ),
    "tech": (
        "nvidia", "semiconductor", "smartphone", "iphone",
        "android", "software", "cyberattack", "cyber attack",
        "hackers", "hacking", "data breach", "spacex", "starlink",
        "robot", "robots", "robotics", "huawei",
        "tiktok", "samsung", "google", "quantum",
        "blockchain", "crypto", "bitcoin", "5g", "smart glasses",
        "data centre", "data center",
    ),
    "ai": (
        "artificial intelligence", "machine learning", "chatgpt",
        "openai", "deepseek", "anthropic", "llm",
        "large language model", "neural network", "generative ai",
        "deep learning", "chatbot", "chatbots", "gpt",
        "foundation model", "ai",
    ),
    "science": (
        "nasa", "climate change", "global warming", "researchers",
        "scientists", "study finds", "study shows", "species",
        "fossil", "dinosaur", "planet", "planets", "mars",
        "moon landing", "telescope", "evolution", "dna", "genome",
        "physics", "chemistry", "astronomy", "archaeology",
        "extinct", "ecosystem", "glacier", "antarctic", "arctic",
    ),
    "health": (
        "vaccine", "vaccines", "vaccination", "hospital", "hospitals",
        "patients", "disease", "cancer", "diabetes", "nhs",
        "healthcare", "doctors", "nurses", "pandemic", "epidemic",
        "outbreak", "virus", "infection", "treatment", "clinic",
        "mental health", "dementia", "alzheimer", "obesity",
        "surgery", "diagnosis", "blood test", "cdc", "nih",
        "adhd", "autism", "contraception",
    ),
    "us": (
        "united states", "u.s.", "usa", "america", "american",
        "california", "texas", "florida", "new york", "chicago",
        "los angeles", "houston", "phoenix", "seattle", "boston",
        "atlanta", "detroit", "ohio", "pennsylvania", "arizona",
        "colorado", "oregon", "nevada", "michigan", "minnesota",
        "wisconsin", "missouri", "tennessee", "alabama", "louisiana",
        "kentucky", "indiana", "iowa", "kansas", "nebraska",
        "oklahoma", "new mexico", "utah", "idaho", "montana",
        "wyoming", "alaska", "hawaii", "vermont", "maine",
        "rhode island", "delaware", "maryland", "virginia",
        "west virginia", "north carolina", "south carolina",
        "new jersey", "connecticut", "massachusetts",
        "new hampshire", "arkansas", "mississippi",
        "north dakota", "south dakota", "san francisco", "dallas",
        "miami", "denver", "portland", "las vegas", "nashville",
        "baltimore", "cleveland", "pittsburgh", "st. louis",
        "saint louis", "san diego", "san jose", "san antonio",
    ),
    "culture": (
        "actor", "actress", "comedian", "film", "movie", "movies",
        "album", "concert", "novel", "author", "book", "books",
        "museum", "exhibition", "theatre", "theater", "opera",
        "ballet", "festival", "oscar", "oscars", "bafta", "grammy",
        "singer", "band", "song",
    ),
    "opinion": (
        "opinion", "editorial", "column", "commentary",
    ),
}

#: Supporting words: two distinct hits are needed (score 1 each).
WEAK_KEYWORDS: dict[str, tuple[str, ...]] = {
    "sports": (
        "match", "goal", "goals", "striker", "midfielder",
        "defender", "goalkeeper", "coach", "head coach", "team",
        "teams", "player", "players", "win", "wins", "won",
        "defeat", "draw", "score", "scored", "fixture", "season",
        "club", "stadium", "victory", "tournament", "league",
        "innings", "wicket", "foul", "rivals", "play for",
    ),
    "politics": (
        "party", "parties", "leader", "leaders", "policy",
        "policies", "summit", "treaty", "sanctions", "westminster",
        "downing street", "capitol", "senator", "lawmaker", "mp",
        "mps", "legislation", "campaign", "polls", "white house",
        "opposition",
    ),
    "business": (
        "company", "companies", "business", "businesses", "market",
        "markets", "price", "prices", "jobs", "workers", "wages",
        "cost of living", "bank", "banks", "investor", "investors",
        "trade", "exports", "imports", "ceo", "chief executive",
        "job cuts", "layoffs", "taxes", "shopping", "shoppers",
        "earn", "earnings", "oil",
    ),
    "tech": (
        "technology", "digital", "online", "internet", "computer",
        "computers", "social media", "video game", "video games",
        "gaming", "gamers", "cyber", "device", "devices",
        "app", "apps", "algorithm", "satellite", "satellites",
        "apple",
    ),
    "ai": (),
    "science": (
        "science", "scientific", "discovery", "discoveries",
        "study", "experiment", "laboratory", "lab", "space",
        "solar", "lunar", "orbit", "rocket", "wildlife", "animals",
        "research",
    ),
    "health": (
        "medical", "medicine", "public health", "health officials",
        "health", "wellbeing", "diet", "exercise", "sleep",
        "therapy", "therapist", "drug", "drugs", "symptoms",
    ),
    "us": (),
    "culture": (
        "acting", "music", "musician", "artist", "artists",
        "painting", "sculpture", "dance", "poetry", "poet",
    ),
    "opinion": (),
}

#: "Team A v Team B" in a headline is a sports signal (BBC style:
#: "Arsenal v Man City"). Weak (score 1) so a bare "A v B" (also a
#: court-case form) cannot file a story on its own.
_VS_RE = re.compile(r"\b[A-Z][A-Za-z']+(?: [A-Z][A-Za-z']+)* v [A-Z][A-Za-z']+")

# ---------------------------------------------------------------------------
# War / conflict topics
# ---------------------------------------------------------------------------

#: Topic id -> (label, side A terms, side B terms). A story matches a
#: topic only when its headline/body names BOTH sides. Labels are
#: the owner's wording. Order is the menu order (same as
#: frontend/src/data/sections.js TOPICS and sitegen TOPIC_PAGES):
#: Iran vs America, Iran vs Israel, Ukraine vs Russia, then the
#: newer topics — classify_topics returns matches in this order.
TOPICS: dict[str, dict] = {
    "iran-us": {
        "label": "Iran vs America",
        "side_a": ("iran", "iranian", "tehran"),
        "side_b": ("united states", "u.s.", "usa", "america",
                   "american", "trump", "biden", "pentagon",
                   "white house"),
        # Case-sensitive: bare "US" in headlines means the country,
        # but case-insensitive "us" would match the pronoun everywhere.
        "side_b_cs": ("US",),
    },
    "iran-israel": {
        "label": "Iran vs Israel",
        "side_a": ("iran", "iranian", "tehran"),
        "side_b": ("israel", "israeli", "netanyahu", "tel aviv", "idf"),
    },
    "ukraine-russia": {
        "label": "Ukraine vs Russia",
        "side_a": ("ukrain", "ukraine", "ukrainian", "kyiv", "kiev",
                   "zelensky",),
        "side_b": ("russia", "russian", "putin", "kremlin", "moscow"),
    },
    "israel-gaza": {
        "label": "Israel vs Gaza",
        "side_a": ("israel", "israeli", "netanyahu", "tel aviv", "idf"),
        "side_b": ("gaza", "gazan", "hamas", "rafah", "khan younis"),
    },
    "sudan-rsf": {
        "label": "Sudan vs RSF",
        "side_a": ("sudan", "sudanese", "khartoum", "burhan"),
        "side_b": ("rsf", "rapid support forces", "hemedti", "dagalo"),
    },
    "myanmar-rebels": {
        "label": "Myanmar vs Rebels",
        "side_a": ("myanmar", "burma", "burmese", "naypyidaw",
                   "yangon", "tatmadaw"),
        "side_b": ("rebel", "rebels", "resistance", "pdf",
                   "people's defence force", "people's defense force"),
    },
    "yemen-houthis": {
        "label": "Yemen vs Houthis",
        "side_a": ("yemen", "yemeni", "sanaa", "aden"),
        "side_b": ("houthi", "houthis", "ansar allah"),
    },
    "syria-rebels": {
        "label": "Syria vs Rebels",
        "side_a": ("syria", "syrian", "damascus", "aleppo", "assad"),
        "side_b": ("rebel", "rebels", "hts", "hayat tahrir", "sdf",
                   "kurdish"),
    },
}

TOPIC_IDS = tuple(TOPICS)


# ---------------------------------------------------------------------------
# Matching helpers
# ---------------------------------------------------------------------------

def _boundary_re(phrase: str) -> "re.Pattern[str]":
    """Word-boundary regex for a keyword phrase (lookarounds, so
    ``u.s.`` and ``ai`` match — a trailing ``\\b`` would not, the
    phrase ends in a non-word character)."""
    return re.compile(r"(?<![A-Za-z0-9])" + re.escape(phrase.lower())
                      + r"(?![A-Za-z0-9])", re.IGNORECASE)


_STRONG_RES = {
    section: [_boundary_re(k) for k in words]
    for section, words in STRONG_KEYWORDS.items()
}
_WEAK_RES = {
    section: [_boundary_re(k) for k in words]
    for section, words in WEAK_KEYWORDS.items()
}
_TOPIC_RES = {
    topic: ([_boundary_re(t) for t in spec["side_a"]]
            + [_boundary_re(t) for t in spec.get("side_a_cs", ())],
            [_boundary_re(t) for t in spec["side_b"]]
            + [re.compile(r"(?<![A-Za-z0-9])" + re.escape(t)
                          + r"(?![A-Za-z0-9])")
               for t in spec.get("side_b_cs", ())])
    for topic, spec in TOPICS.items()
}

#: AI beat override (Phase 31): the distinctive AI terms — the ai
#: STRONG list minus the bare word "ai" — plus the bare word "AI"
#: in the headline. A story matching one of these is unambiguously
#: about AI, so it files under AI even when its feed bucket says
#: Technology. "gemini" is deliberately NOT an AI term: the
#: constellation (NASA skywatching) would false-positive.
_AI_OVERRIDE_RES = [_boundary_re(t) for t in STRONG_KEYWORDS["ai"]
                    if t != "ai"]
_AI_TITLE_RE = _boundary_re("ai")


def _text(article: dict) -> str:
    """Headline + body text for content signals: the Mode A full
    text when present, else the Mode C summary, else the feed
    description. (Mode C is retired from publishing, but the
    classifier still handles it — a retired article re-checked
    later must classify the same way.)"""
    parts = [
        article.get("title") or "",
        article.get("body_text") or "",
        article.get("independent_summary") or "",
        article.get("summary") or "",
    ]
    return " ".join(p for p in parts if p)


def _ai_override(article: dict) -> bool:
    """True when the article is unambiguously about AI: a
    distinctive AI term anywhere in the headline/body, or the bare
    word "AI" in the headline. A bare "ai" in the body alone does
    not trigger it — too many tech stories merely mention AI in
    passing (a datacentre campaign, a word-of-the-year piece)."""
    if any(rx.search(_text(article)) for rx in _AI_OVERRIDE_RES):
        return True
    return bool(_AI_TITLE_RE.search(article.get("title") or ""))


def _metadata_section(article: dict) -> str | None:
    """Section from the article's own feed/category metadata, most
    specific first: the RSS item's categories, then the source's
    category. Returns None when the metadata says nothing usable
    (world / general / unknown)."""
    candidates: list[str] = []
    feed_categories = article.get("feed_categories") or []
    candidates.extend(str(c) for c in feed_categories)
    if article.get("category"):
        candidates.append(str(article["category"]))
    for candidate in candidates:
        section = _METADATA_SECTION.get(candidate.strip().lower())
        if section is not None:
            return section
    return None


def _content_scores(text: str, title: str) -> dict[str, int]:
    """Score each section from the content signals."""
    scores: dict[str, int] = {}
    for section, patterns in _STRONG_RES.items():
        hits = sum(1 for rx in patterns if rx.search(text))
        if hits:
            scores[section] = scores.get(section, 0) + _STRONG * hits
    for section, patterns in _WEAK_RES.items():
        hits = sum(1 for rx in patterns if rx.search(text))
        if hits:
            scores[section] = scores.get(section, 0) + _WEAK * hits
    # "Team A v Team B" headline form: one weak sports point.
    if _VS_RE.search(title or ""):
        scores["sports"] = scores.get("sports", 0) + _WEAK
    return scores


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

#: Manual section override, stored per article in
#: ``article_metadata.extra["section_override"]`` and carried
#: into the article dict by the sitegen build. A human (or a
#: repair script) sets it when the classifier files a story
#: wrong and no rule change is warranted — e.g. a Congress
#: permitting bill that merely mentions "artificial intelligence"
#: once, which the AI beat override files under AI. Only these
#: section ids are honoured; anything else is ignored (a typo
#: must never file a story into a nonexistent section).
SECTION_OVERRIDES = frozenset({
    "world", "us", "politics", "business", "tech", "ai",
    "science", "health", "sports", "culture", "opinion",
})


def classify_section(article: dict) -> str:
    """The menu section for one article dict. A manual
    ``section_override`` wins outright (see
    :data:`SECTION_OVERRIDES`); then the AI beat override
    fires (see :func:`_ai_override`); then feed/category
    metadata, then content signals, else World.

    Opinion is Nadeem-only (owner recovery order 2026-12-20):
    the Opinion section carries the daily pieces bylined
    Nadeem and nothing else. A wire/feed column or commentary
    piece (e.g. a sports column the feed tags "opinion")
    files under its subject section instead — metadata and
    content signals for "opinion" are ignored for every
    author except Nadeem, whose pieces are always Opinion."""
    is_nadeem = (article.get("author") or "").strip() == "Nadeem"
    if is_nadeem:
        return "opinion"
    override = (article.get("section_override") or "").strip().lower()
    if override in SECTION_OVERRIDES and override != "opinion":
        return override
    if _ai_override(article):
        return "ai"
    section = _metadata_section(article)
    if section is not None and section != "opinion":
        return section
    text = _text(article)
    scores = _content_scores(text, article.get("title") or "")
    scores.pop("opinion", None)
    best: str | None = None
    best_score = 0
    for section in SECTION_PRIORITY:
        if section == "opinion":
            continue
        score = scores.get(section, 0)
        if score >= _THRESHOLD and score > best_score:
            best = section
            best_score = score
    return best or "world"


#: Manual topics override, stored per article in
#: ``article_metadata.extra["topics_override"]`` and carried
#: into the article dict by the sitegen build — the same
#: mechanism as ``section_override`` (see :data:`SECTION_OVERRIDES`).
#: A human (or a repair script) sets it when the classifier files
#: a story to the wrong topic(s) and no rule change is warranted —
#: e.g. a petrol-prices story that merely mentions "the US-Israel
#: conflict with Iran", which the both-sides rule files under
#: iran-us and iran-israel. The override replaces the computed
#: list outright (an empty list clears all topics); unknown ids
#: are dropped, and the result is in TOPIC_IDS order.
def classify_topics(article: dict) -> list[str]:
    """War/conflict topic ids for one article dict, in TOPICS order.
    A topic matches only when BOTH sides are named in the
    headline/body — unless a manual ``topics_override`` is set,
    which wins outright."""
    override = article.get("topics_override")
    if override is not None:
        wanted = {str(t).strip().lower() for t in override}
        return [t for t in TOPIC_IDS if t in wanted]
    text = _text(article)
    matched: list[str] = []
    for topic in TOPIC_IDS:
        side_a, side_b = _TOPIC_RES[topic]
        if (any(rx.search(text) for rx in side_a)
                and any(rx.search(text) for rx in side_b)):
            matched.append(topic)
    return matched


def classify(article: dict) -> dict:
    """``{"section": ..., "topics": [...]}`` for one article dict."""
    return {
        "section": classify_section(article),
        "topics": classify_topics(article),
    }


# ---------------------------------------------------------------------------
# One event = one section (#52 MAP-CATEGORY, 2026-12-03)
# ---------------------------------------------------------------------------
# The same event split across sections (live: Buffett's death in
# World x4 + Business x2) is a mixed-category mapping. The
# same-event publish guard (#51) stops a NEW second page for the
# event, so a new split cannot arise; these helpers resolve the
# section for a set of articles that ARE the same event (e.g. the
# already-published Buffett set, or a story group at build time):
# the dominant section is the majority section of the members
# (each member classified by :func:`classify_section`), ties go
# to the earliest-published member's section, then to
# ``SECTION_PRIORITY`` order. Cross-file the rest as related
# links, not as separate articles in other sections — the build
# applies the winning section to every member of the event.

def dominant_section_for_event(articles: list[dict]) -> str:
    """The one section for a same-event article set. ``"world"``
    for an empty set. Pure function over article dicts (each with
    the keys :func:`classify_section` reads, plus optional
    ``published_at`` / ``original_published_at`` for the
    earliest-member tie-break)."""
    if not articles:
        return "world"
    sections = [classify_section(a) for a in articles]
    counts: dict[str, int] = {}
    for section in sections:
        counts[section] = counts.get(section, 0) + 1
    best_count = max(counts.values())
    winners = [s for s, c in counts.items() if c == best_count]
    if len(winners) == 1:
        return winners[0]
    # Tie: the earliest-published member's section wins. A
    # member with no date sorts last (it cannot be "earliest").
    def _sort_key(item):
        article, _section = item
        stamp = (article.get("original_published_at")
                 or article.get("published_at")
                 or article.get("discovered_at"))
        return (stamp is None, stamp)

    earliest = min(zip(articles, sections), key=_sort_key)
    if earliest[1] in winners:
        return earliest[1]
    for section in SECTION_PRIORITY:
        if section in winners:
            return section
    return winners[0]


def assign_event_sections(articles: list[dict]) -> list[str]:
    """Sections for ``articles`` with one event = one section:
    articles that are the same event (see
    :func:`fingerprints.same_event`) all get their event's
    dominant section; every other article keeps its own
    :func:`classify_section` result. Returns a section per input
    article, in input order. Pure function — the build applies
    the returned sections (the related-links cross-filing is the
    build's job, not this function's). Grouping is pairwise
    (union-find over :func:`same_event`), not fingerprint
    equality: "Warren Buffett, US investor who built Berkshire
    Hathaway, dies at 96" names Berkshire Hathaway too, so its
    dated fingerprint differs from "Warren Buffett dies at 96"
    even though both are the same event."""
    from backend.app.services.fingerprints import same_event
    parent = list(range(len(articles)))

    def _find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def _union(a: int, b: int) -> None:
        ra, rb = _find(a), _find(b)
        if ra != rb:
            parent[rb] = ra

    def _stamp(article: dict):
        return (article.get("original_published_at")
                or article.get("published_at")
                or article.get("discovered_at"))

    for i in range(len(articles)):
        for j in range(i + 1, len(articles)):
            if same_event(articles[i].get("title") or "",
                          articles[j].get("title") or "",
                          _stamp(articles[i]), _stamp(articles[j])):
                _union(i, j)
    groups: dict[int, list[int]] = {}
    for i in range(len(articles)):
        groups.setdefault(_find(i), []).append(i)
    sections = [classify_section(a) for a in articles]
    for members in groups.values():
        if len(members) < 2:
            continue
        dominant = dominant_section_for_event(
            [articles[i] for i in members])
        for i in members:
            sections[i] = dominant
    return sections
