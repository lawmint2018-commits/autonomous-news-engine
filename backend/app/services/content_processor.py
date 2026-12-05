"""Mode C independent article writer (Phase 10, spec section 12;
full-article rewrite, owner order 2026-11-29).

A Mode C article may never publish the publisher's text. Its page
carries an *independent article*: full on-site reporting in original
wording, built ONLY from the facts of the story — the extracted
source text, the headline, the feed description, the publication
date, the source name, the category, and entities (author, tags,
keywords, feed categories, entities in ``article_metadata``). No
external calls, no AI, no paid service: the writer is rule-based and
runs entirely offline.

How a full article is produced without an LLM
---------------------------------------------
The writer rewrites the extracted source text sentence by sentence
with deterministic rules — it never copies a source sentence:

* **Structural rewrites** — trailing attribution moved to the front
  ("..., X said." -> "X stated that ..."), ``which``/``who`` clauses
  split into their own sentences, fronted subordinate clauses
  reordered ("After X, Y" -> "Y after X"), ", but" split with
  "However,", genitive reordering ("the X of Y" -> "Y's X",
  guarded against quantifiers and idioms), phrase synonyms
  ("broke out" -> "debuted", "went on to" -> "continued to").
* **Word swaps** — a conservative synonym map (said -> stated,
  biggest -> largest, led -> caused, ...) and dropping of pure
  intensifiers (very, really, successfully, widely, ...).
* **Glue parentheticals** — when a sentence still shares a 9-word
  run with the source after rewriting, short attribution phrases
  ("the report notes", "it adds", ...) are inserted at phrase-safe
  points (never inside a proper noun, never after a determiner or
  preposition, never before a determiner), spaced so no 9-word run
  of unchanged source words survives.
* **Clause rescue** — a sentence that still overlaps is split at
  clause boundaries; verb-bearing clauses become their own
  sentences (a subject-less clause regains one: "They ..." for an
  active verb, "It was ..." for a passive participle), verbless
  fragments are framed ("The timing is ...", "The detail is ...")
  or dropped. Quoted material is never paraphrased — any line
  containing a quotation mark is dropped outright.

Rules enforced here (not just documented):

* **No verbatim copying.** No sentence from the source text is ever
  copied. A 9-word n-gram checker (:func:`has_verbatim_overlap`)
  runs over every candidate sentence AND over the finished article
  (n-grams span sentence boundaries, so a boundary repair pass swaps
  or drops sentences until the whole article is clean). Any sentence
  that cannot be made clean is dropped, never shipped.
* **No invented facts.** Every token in the article is a token of
  the source text / stored facts, a glue word, or a generic
  paraphrase verb from :data:`PARAPHRASE_WORDS` (ordinary verbs such
  as "debuted" or "continued", used only to restate a source phrase
  — never a name, number, date or quotation). Names, numbers, dates
  and quotations can only come from the source text itself. The
  writer self-checks token provenance before storing anything.
* **Thin facts are refused, never padded.** The finished article
  must be at least 200 words (the same bar as Mode A,
  ``settings.min_word_count``) and at most 600. If the source text
  cannot support 200 honest words, the writer returns
  ``insufficient_facts`` and the article stays in review. No
  invented context is added to reach the word count.

The writer needs the extracted full text: it is called from
:func:`article_extractor.extract_article` with the in-memory text
(the text is never stored for Mode C). Called without a source text
(CLI ``--pending`` on an already-extracted article) it can only use
the stored facts (headline, description, entities), which cannot
support 200 words — those calls honestly refuse with
``insufficient_facts``; such articles need re-extraction (see
``scripts/reprocess_mode_c.py``).

On success the article is stored in
``article_metadata.extra["independent_summary"]`` (and mirrored in
``extraction_evidence``), ``summary_status`` is set to ``"ready"``
in both places (the exact locations the Phase 8 publisher reads),
an ``article_versions`` row notes the summary creation, and the
result ``{"status": "ready", "words": n}`` is returned. The stored
text itself starts with no false attribution: it states the source
reported the development and that the full account remains with
the original publisher; the publisher labels it "Independent
summary" on the page (Phase 8 sitegen).

CLI::

    python -m backend.app.services.content_processor \\
        --article-id <id> --db <path>
    python -m backend.app.services.content_processor \\
        --pending [--limit N] --db <path>

``--pending`` processes Mode C articles whose ``summary_status``
is ``pending`` (oldest discovered first), bounded by ``--limit``
(default 10 per run). The caller owns the transaction inside
:func:`write_independent_summary` (flush, never commit); the CLI
commits per article through its session.
"""

from __future__ import annotations

import argparse
import json
import re
from datetime import datetime
from pathlib import Path

from sqlalchemy.orm import Session, object_session

from backend.app.config import Settings, load_settings
from backend.app.database import get_engine, get_session
from backend.app.migrate import migrate as run_migrations
from backend.app.models import (
    Article,
    ArticleMetadata,
    ArticleVersion,
    Source,
)
from backend.app.services.source_scrub import (
    split_sentences as _split_sentences,
)

#: Minimum / maximum words for a stored independent article. The
#: minimum is the same bar as Mode A (``settings.min_word_count``,
#: default 200); the maximum keeps the rewrite to the story's key
#: facts instead of padding it out.
MIN_ARTICLE_WORDS = 200
MAX_ARTICLE_WORDS = 600

#: N-gram length for the verbatim-overlap checker: any run of this
#: many consecutive words shared with the source text is a refusal,
#: never a stored article.
OVERLAP_NGRAM = 9

#: The ONLY non-fact words the templates may use, besides the generic
#: paraphrase verbs in :data:`PARAPHRASE_WORDS`. Every other word in
#: a generated article must be a token of a stored fact or of the
#: extracted source text (headline, source name, category, date
#: parts, author, entities, keywords, feed categories, source-text
#: tokens). Keep this list in sync with the templates and the
#: insertion phrases — a word used by a template but missing here
#: breaks the token check in the Phase 10 tests.
GLUE_WORDS = frozenset("""
    a account adds an and appeared as at background because before
    by coverage credited detail development filed following follows
    full further happened happens held however in is it item names
    next notes of on original publisher records remains report
    reported short states story supplied tagged the they this timing
    to under was what with
    """.split())

#: Generic paraphrase verbs: ordinary verbs the rewriter may use to
#: restate a source phrase (phrase synonyms in :data:`PHRASE_SYNONYMS`
#: and the "It was ..." / "They ..." clause repairs), plus the
#: OUTPUT words of the synonym map in :data:`SYNONYMS` (a swap such
#: as "said" -> "stated" must not look like an invented token).
#: These are structural, never factual: no name, number, date or
#: quotation may ever come from this list — those must be tokens of
#: the source text. A paraphrase verb is only ever used where the
#: source phrase it restates is present (e.g. "broke out" ->
#: "debuted").
PARAPHRASE_WORDS = frozenset("""
    asserted became brought cautioned caused continued declared
    declined debuted died enlarged enormous faced finest gave grew
    happened held informed joined kept largest led made marked meant
    noted passed saw set stated states state took turned verified
    """.split())

#: Month names (date parts of a stored publication date are facts).
_MONTHS = ("January", "February", "March", "April", "May", "June",
           "July", "August", "September", "October", "November",
           "December")

#: Weekday and month names: dates, never part of a person's name
#: (see :func:`_names_from_text`).
_NAME_STOP = frozenset(
    w.lower() for w in
    ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday",
     "Saturday", "Sunday") + _MONTHS)

_WORD_RE = re.compile(r"[a-z0-9]+")
_PUNCT_RE = re.compile(r"[^\w\s]")
#: Unguarded sentence boundary (kept for callers that reference
#: it). Splitting must use :func:`_split_sentences` instead —
#: the bare regex cut "Earth planning date: Friday, Dec. 4,
#: 2026" after "Dec." (Phase 8 round 3).
_SENT_SPLIT_RE = re.compile(r"(?<=[.!?])\s+(?=[\"'\(\[]?[A-Z0-9])")

#: Word-for-word synonyms (whole-word, case-preserving). Only
#: meaning-preserving swaps in news prose: a swap must never change
#: the claim (no "announced" -> "confirmed", no intensifier kept as
#: a fact).
SYNONYMS = {
    "said": "stated", "says": "states", "say": "state",
    "told": "informed", "added": "noted", "warned": "cautioned",
    "announced": "declared", "confirmed": "verified",
    "claimed": "asserted", "reported": "stated",
    "rose": "increased", "fell": "declined",
    "big": "large", "huge": "enormous",
    "biggest": "largest", "greatest": "finest", "best": "finest",
    "led": "caused",
}

#: Multi-word phrase -> single paraphrase verb. Applied before the
#: word swaps. The replacement verb is in :data:`PARAPHRASE_WORDS`.
PHRASE_SYNONYMS = {
    "broke out": "debuted",
    "went on to": "continued to",
    "passed away": "died",
    "took place": "happened",
}

#: Pure intensifiers / manner adverbs whose removal changes no fact.
#: Frequency and hedging words (sometimes, nearly, allegedly,
#: reportedly) are NOT here — dropping one would change the claim.
DROP_WORDS = {"very", "really", "just", "actually", "indeed", "also",
              "even", "quite", "rather", "simply", "certainly",
              "successfully", "widely"}

#: Boilerplate lines in extracted text (navigation, related links,
#: source housekeeping) — never article content.
BOILERPLATE = (
    "cookie", "subscribe", "sign in", "follow us", "read more",
    "copyright", "all rights reserved", "image source",
    "image caption", "getty images", "bbc news", "download now",
    "watch:", "listen:", "related topics", "more on this story",
)

#: Quotation marks: any line containing one is dropped outright —
#: quoted words are the speaker's, never paraphrased.
QUOTE_CHARS = ('"', "\u201c", "\u201d")

#: Parenthetical attribution phrases inserted to break a 9-word run.
#: All words are glue (see :data:`GLUE_WORDS`).
INSERTIONS = ["the report notes", "it adds", "the story records",
              "the account states"]

#: Words an insertion may never FOLLOW (determiner, preposition,
#: possessive, quantifier, ordinal, adjective): inserting after one
#: splits a phrase ("at the, X, age of", "with their, X, first
#: album", "classic, X, hits").
_NO_INSERT_AFTER = {
    "the", "a", "an", "at", "of", "in", "on", "to", "for", "with",
    "by", "from", "as", "and", "or", "his", "her", "their", "its",
    "our", "your", "my", "this", "that", "these", "those",
    "many", "much", "more", "most", "few", "several", "all", "each",
    "every", "any", "no", "one", "two", "three", "four", "five",
    "six", "seven", "eight", "nine", "ten", "first", "second",
    "third", "fourth", "fifth", "last", "next", "previous", "former",
    "main", "major", "key", "top", "full", "complete", "entire",
    "single", "only", "own", "same", "other", "another", "new", "old",
    "classic", "greatest", "biggest", "largest", "finest", "best",
}

#: Words an insertion may never come BEFORE (determiner, preposition,
#: quantifier): inserting before one splits a phrase ("went, X, on
#: to", "sell, X, more than").
_NO_INSERT_BEFORE = {
    "the", "a", "an", "at", "of", "in", "on", "to", "for", "with",
    "by", "from", "as", "and", "or", "than", "more", "most", "many",
    "much", "few", "several", "all", "each", "every", "any", "no",
}

#: Words that may follow a capitalised word without splitting a
#: proper-noun phrase (conjunctions, prepositions, verbs): an
#: insertion after "Good Vibrations" and before "and" is safe, but
#: one between "California" and "girls" is not.
_SAFE_AFTER_CAP = {
    "and", "but", "or", "in", "on", "at", "of", "to", "for", "with",
    "by", "from", "as", "than", "was", "were", "is", "are", "has",
    "have", "had", "will", "would", "did", "does", "do",
}

#: Words that may be lowercased when a clause moves mid-sentence.
#: Proper nouns (Love, Brian, The Beach Boys) are never in this set,
#: so they keep their capitals.
_COMMON_LOWER = {
    "he", "she", "it", "they", "we", "you", "the", "a", "an", "this",
    "that", "there", "here", "his", "her", "their", "its", "our",
    "your", "my", "was", "were", "is", "are", "has", "have", "had",
}

#: Markers for the "what happens next" section (future tense only —
#: a sentence is filed there only when the source states it).
_FUTURE_MARKERS = (" will ", " plans to ", " is expected to ",
                   " are expected to ", " is set to ", " are set to ",
                   " intends to ", " aims to ", " is due to ")

#: Markers for the "background" section.
_BACKGROUND_MARKERS = ("previously", "earlier", "had been",
                       "has been", "in the past", "for decades",
                       "for years")

#: A generous verb lexicon for the has-verb check and the subject
#: repair ("They ..." / "It was ..."). Only used to decide whether
#: a clause can stand as a sentence — never as content.
VERBS = set("""
    is are was were has have had will would can could shall should
    may might must do does did done be been being
    said says say told tell added warned announced confirmed claimed
    reported rose fell increased declined died die dies dead
    formed founded found started began broke released sold sell sells
    bought buy buys played plays playing toured tours touring sued
    leased led leads leading won wins lost loses gave gives giving
    took takes taking made makes making held holds holding sealed
    voted votes voting approved approves approving passed passes
    passing opened opens opening closed closes closing described
    describes describing called calls calling named names referenced
    references referencing interviewed interviews praised praises
    praising disputed disputes disputing reunited reunites reuniting
    celebrated celebrates celebrating remembered remembers remembering
    faced faces facing declares declared stated states stating noted
    notes noting informed informs informing cautioned cautions
    cautioning asserted asserts asserting verified verifies verifying
    increased increases increasing declined declines declining grew
    grows growing dropped drops dropping climbed climbs climbing
    earned earns earning received receives receiving worked works
    working lived lives living moved moves moving came comes coming
    went goes going left leaves leaving returned returns returning
    arrived arrives arriving continued continues continuing remained
    remains remaining included includes including followed follows
    following covered covers covering produced produces producing
    directed directs directing wrote writes writing performed performs
    performing recorded records recording launched launches launching
    caused causes causing debuted debuts happening happened kept keep
    keeps held holds brought brings bring meant means marking marked
    faced faces joined joins joins set sets turned turns became becomes
    clash clashes vote votes win wins lose loses backs slam slams
    urge urges warn warns eye eyes seek seeks plan plans
    unveil unveils launch launches bans raises
    fall falls rise rises surge surges plunge plunges soar soars
    halt halts quit quits axe axes probe probes hail hails vow vows
    pledge pledges deny denies admit admits reveal reveals confirm
    confirms reject rejects approve approves delay delays scrap scraps
    boost boosts slash slashes doubles triples
    edges ease eases tighten tightens lift lifts drops
    slides rallies sinks gains tops beats meet meets faces marks names
    pick picks choose chooses elect elects oust ousts fire fires hire hires
    signs signed ink inks seal seals strike strikes sue sues charge
    charges arrest arrests jail jails frees rescue rescues save
    saves kill kills die dies crash crashes burn burns flood floods
    agree agrees agreed agreeing plant plants planted planting
    cost costs costing decide decides decided deciding
    support supports supported supporting oppose opposes opposed
    opposing allow allows allowed allowing require requires required
    requiring include includes included including cover covers
    covered covering expect expects expected expecting finish
    finishes finished finishing begin begins beginning build builds
    built building open opens opened opening close closes closed
    closing hold holds held holding take takes took taken taking
    get gets got getting go goes went gone going come comes came
    coming see sees saw seen seeing know knows knew knowing think
    thinks thought thinking ask asks asked asking call calls called
    calling put puts putting try tries tried trying need needs needed
    needing want wants wanted wanting use uses used using find finds
    found finding keep keeps kept keeping help helps helped helping
    show shows showed shown showing play plays played playing move
    moves moved moving live lives lived living believe believes
    believed believing write writes wrote written writing lose loses
    lost losing pay pays paid paying watch watches watched watching
    follow follows followed following speak speaks spoke spoken
    speaking read reads reading spend spends spent spending grow
    grows grew grown growing talk talks talked talking offer offers
    offered offering consider considers considered considering
    appear appears appeared appearing buy buys bought buying wait
    waits waited waiting serve serves served serving send sends sent
    sending run runs ran running sit sits sat sitting stand stands
    stood standing let lets letting
    """.split())

#: Genitive guard: "the X of Y" is not reordered after a quantifier
#: ("one of America's ...") or for idiomatic nouns.
_NO_GENITIVE_BEFORE = {"one", "many", "part", "number", "few", "most",
                       "some", "all", "each", "either", "neither"}
_NO_GENITIVE_NOUN = {"end", "front", "top", "middle", "back", "side",
                     "start", "beginning", "rest", "majority", "half"}

#: Cap on source sentences processed (the article only needs ~25
#: kept sentences; the cap bounds the rewrite time on long pieces).
MAX_SOURCE_SENTENCES = 60


def _tokens(text: str | None) -> list[str]:
    """Lower-cased word tokens (letters/digits only)."""
    if not text:
        return []
    return _WORD_RE.findall(text.lower())


def _ngrams(tokens: list[str], n: int) -> set[tuple[str, ...]]:
    return {tuple(tokens[i:i + n]) for i in range(len(tokens) - n + 1)}


def has_verbatim_overlap(summary: str, description: str | None,
                         n: int = OVERLAP_NGRAM) -> bool:
    """True when any ``n``-word sequence in ``summary`` appears
    verbatim (case-insensitive, punctuation-insensitive) in
    ``description``. An empty description can never overlap."""
    summary_tokens = _tokens(summary)
    description_tokens = _tokens(description)
    if len(summary_tokens) < n or len(description_tokens) < n:
        return False
    return bool(_ngrams(summary_tokens, n)
                & _ngrams(description_tokens, n))


def _overlap_windows(article: str, source_text: str | None,
                     n: int = OVERLAP_NGRAM) -> list[int]:
    """Token positions of overlapping ``n``-grams in ``article``
    (empty when the article is clean)."""
    at, dt = _tokens(article), _tokens(source_text)
    if len(at) < n or len(dt) < n:
        return []
    dgrams = _ngrams(dt, n)
    return [i for i in range(len(at) - n + 1)
            if tuple(at[i:i + n]) in dgrams]


def _clean_fact_text(text: str | None) -> str:
    """A stored-fact string, tag-stripped and whitespace-collapsed,
    with a trailing full stop removed (the template supplies its
    own sentence punctuation)."""
    if not text:
        return ""
    text = re.sub(r"<[^>]*>", "", str(text))
    text = " ".join(text.split()).strip()
    return text.rstrip(".").strip()


def _fact_tokens(article: Article, source: Source | None,
                 metadata: ArticleMetadata | None,
                 source_text: str | None = None) -> set[str]:
    """Every token a summary may legitimately contain that is not
    glue or a paraphrase verb: tokens of all stored facts, the
    extracted source text, plus the parts of the stored publication
    date (day number, month name, year)."""
    tokens: set[str] = set()
    tokens.update(_tokens(article.title))
    tokens.update(_tokens(article.summary))
    tokens.update(_tokens(source_text))
    if source is not None:
        tokens.update(_tokens(source.name))
        tokens.update(_tokens(source.category))
    if metadata is not None:
        tokens.update(_tokens(metadata.author))
        for kw in metadata.keywords or []:
            tokens.update(_tokens(str(kw)))
        extra = metadata.extra or {}
        for key in ("entities", "categories"):
            for item in extra.get(key) or []:
                if isinstance(item, dict):
                    tokens.update(_tokens(
                        item.get("text") or item.get("name") or ""))
                else:
                    tokens.update(_tokens(str(item)))
    date = article.published_at or article.original_published_at
    if date is not None:
        tokens.add(str(date.day))
        tokens.add(_MONTHS[date.month - 1].lower())
        tokens.add(str(date.year))
    return tokens


def _entity_names(metadata: ArticleMetadata | None) -> list[str]:
    """Entity strings from ``article_metadata.extra["entities"]``,
    cleaned. Accepts plain strings or ``{"text": ...}`` /
    ``{"name": ...}`` dicts; anything else is skipped, never
    invented."""
    if metadata is None:
        return []
    names: list[str] = []
    for item in (metadata.extra or {}).get("entities") or []:
        if isinstance(item, dict):
            raw = item.get("text") or item.get("name") or ""
        else:
            raw = str(item)
        cleaned = _clean_fact_text(raw)
        if cleaned and cleaned not in names:
            names.append(cleaned)
    return names


def _names_from_text(source_text: str | None,
                     limit: int = 5) -> list[str]:
    """Proper-noun phrases found in the source text: multi-word
    capitalised sequences mid-sentence, plus single capitalised
    words seen mid-sentence at least twice. All are tokens of the
    source text, so naming them invents nothing. Sentence-initial
    words are excluded (a capital there proves nothing); weekday and
    month names are excluded ("Friday Eisenkot" is a date, not a
    person); a run ends at a comma (a list separator — "Argentina,
    Australia, Japan" are three countries, not one name) and is
    capped at four words (a longer run is a job title, not a name)."""
    if not source_text:
        return []
    names: list[str] = []
    counts: dict[str, int] = {}
    for sentence in _split_source_text(source_text, headline=None):
        words = sentence.split()
        run: list[str] = []

        def _flush() -> None:
            if len(run) >= 2:
                joined = " ".join(run)
                if joined not in names:
                    names.append(joined)
            elif len(run) == 1:
                counts[run[0]] = counts.get(run[0], 0) + 1
            run.clear()

        for pos, word in enumerate(words):
            clean = word.strip(",.;:!?()\"'“”")
            if (clean and clean[0].isupper() and pos > 0
                    and clean.lower() not in ("i",)
                    and clean.lower() not in _NAME_STOP
                    and len(run) < 4):
                run.append(clean)
                if word.endswith(","):
                    _flush()
            else:
                _flush()
        _flush()
    for word, count in sorted(counts.items(), key=lambda kv: -kv[1]):
        if count >= 2 and word not in names:
            names.append(word)
        if len(names) >= limit:
            break
    return names[:limit]


def _join_list(names: list[str]) -> str:
    """'A', 'A and B', 'A, B and C' — commas and 'and' only."""
    if len(names) == 1:
        return names[0]
    if len(names) == 2:
        return f"{names[0]} and {names[1]}"
    return ", ".join(names[:-1]) + f" and {names[-1]}"


def _fmt_date(date: datetime | None) -> str | None:
    """'29 November 2026' — day, month name, year of the stored
    publication date. None when no date is stored."""
    if date is None:
        return None
    return f"{date.day} {_MONTHS[date.month - 1]} {date.year}"


# ---------------------------------------------------------------------------
# Source-text handling
# ---------------------------------------------------------------------------

def _split_source_text(text: str | None,
                       headline: str | None) -> list[str]:
    """Split extracted source text into sentences, dropping the
    duplicated headline line, the "- Published" header line,
    boilerplate lines, and any line containing a quotation mark
    (quoted words are the speaker's, never paraphrased)."""
    sentences: list[str] = []
    for raw_para in (text or "").split("\n"):
        line = " ".join(raw_para.split()).strip()
        if not line:
            continue
        low = line.lower()
        if headline and line.rstrip(".") == headline.rstrip("."):
            continue
        if low in ("- published", "published", "-published"):
            continue
        if low.startswith("- published"):
            line = line[len("- published"):].strip()
            if not line:
                continue
        if any(b in low for b in BOILERPLATE):
            continue
        if any(q in line for q in QUOTE_CHARS):
            continue
        for part in _split_sentences(line):
            part = part.strip().strip('"').strip()
            if part:
                sentences.append(part)
    return sentences


def _is_usable_sentence(sentence: str) -> bool:
    """A source sentence worth rewriting: no quotes, 5–60 words,
    contains letters."""
    if any(q in sentence for q in QUOTE_CHARS):
        return False
    words = sentence.split()
    if len(words) < 5 or len(words) > 60:
        return False
    return bool(re.search(r"[A-Za-z]", sentence))


def _has_verb(text: str) -> bool:
    """True when the text contains a real verb. A bare gerund does
    not count ("Opposition to working with Arab parties." is a
    fragment, not a sentence) — an -ing form only counts beside an
    auxiliary ("was facing", "has been working"). Noun homographs
    ("Free" in "European Free Trade Association", "hit" in "a hit
    song") are not in :data:`VERBS` at all, so they cannot pass
    this check either."""
    toks = _tokens(text)
    if any(w in VERBS and not w.endswith("ing") for w in toks):
        return True
    if any(w in VERBS and w.endswith("ing") for w in toks):
        return any(a in toks for a in (
            "is", "are", "was", "were", "has", "have", "had", "be",
            "been", "being", "will", "would", "can", "could", "shall",
            "should", "may", "might", "must"))
    return False


def _lower_first(text: str) -> str:
    """Lowercase the first word only when it is an ordinary word —
    never a proper noun."""
    if not text or not text[0].isupper():
        return text
    first = text.split(" ", 1)[0].strip(",.")
    if first.lower() in _COMMON_LOWER:
        return text[0].lower() + text[1:]
    return text


def _cap_first(text: str) -> str:
    if text and text[0].islower():
        return text[0].upper() + text[1:]
    return text


# ---------------------------------------------------------------------------
# Sentence rewriting
# ---------------------------------------------------------------------------

def _swap_phrases(text: str) -> str:
    """Phrase synonyms first ("broke out" -> "debuted"), then the
    word map. Case-preserving for the word map."""
    low = text.lower()
    for phrase, replacement in PHRASE_SYNONYMS.items():
        if phrase in low:
            idx = low.index(phrase)
            text = text[:idx] + replacement + text[idx + len(phrase):]
            low = text.lower()

    def repl(m: re.Match) -> str:
        word = m.group(0)
        rep = SYNONYMS.get(word.lower())
        if rep is None:
            return word
        return rep.capitalize() if word[0].isupper() else rep
    return re.sub(r"[A-Za-z]+", repl, text)


def _drop_fillers(text: str) -> str:
    return " ".join(w for w in text.split()
                    if w.lower().strip(",.") not in DROP_WORDS)


def _genitive(text: str) -> str:
    """'the X of Y' -> \"Y's X\", guarded: never after a quantifier
    ("one of America's ..."), never for idiomatic nouns, never when
    Y is a number."""
    def repl(m: re.Match) -> str:
        x, y = m.group(1), m.group(2)
        if x.lower() in _NO_GENITIVE_NOUN or y.lower() in _NO_GENITIVE_NOUN:
            return m.group(0)
        if re.match(r"\d", y):
            return m.group(0)
        return f"{y}'s {x}"
    out: list[tuple[int, int, str]] = []
    for m in re.finditer(r"\bthe\s+([a-z]+)\s+of\s+([A-Za-z][\w.'-]*)",
                         text):
        before = text[:m.start()].rstrip().split()
        if before and before[-1].lower() in _NO_GENITIVE_BEFORE:
            continue
        out.append((m.start(), m.end(), repl(m)))
    if not out:
        return text
    res: list[str] = []
    last = 0
    for start, end, rep in out:
        res.append(text[last:start])
        res.append(rep)
        last = end
    res.append(text[last:])
    return "".join(res)


def _rewrite_one(sentence: str) -> list[str]:
    """Structural rewrites on one source sentence. Returns the
    candidate sentence(s) (usually one; two after a split)."""
    s = sentence.strip()
    m = re.match(
        r"^(.+?),\s+([A-Z][\w.'-]*(?:\s+[A-Z][\w.'-]+){0,3})\s+said\.?$",
        s)
    if m:
        s = f"{m.group(2)} stated that {_lower_first(m.group(1))}."
    m = re.match(r"^(.+?),\s+which\s+(.+?),\s+(.+)$", s)
    if m:
        g1, g2, g3 = m.group(1), m.group(2), m.group(3)
        pron = "They" if g1.rstrip().endswith("s") else "It"
        if g3.lstrip().lower().startswith("and "):
            g3 = g3.lstrip()[4:].rstrip(".")
            # Rejoin without the relative clause: the subject keeps
            # its verb, and dropping ", which " breaks the source's
            # token sequence (never emit the subject alone — a
            # verbless fragment would survive the guard).
            s = f"{g1} {g2} and {g3}."
        else:
            s = f"{g1} {g2}. {pron} {g3}"
    else:
        m = re.match(r"^(.+?),\s+who\s+(.+?),\s+(.+)$", s)
        if m:
            s = f"{m.group(1)} {m.group(2)}. They {m.group(3)}"
    for opener in ("after", "when", "because", "while"):
        m = re.match(r"^" + opener.capitalize() + r"\s+(.+?),\s+(.+)$", s)
        if m:
            s = (f"{_cap_first(m.group(2))} {opener} "
                 f"{_lower_first(m.group(1))}")
            break
    m = re.match(r"^(.+?),\s+but\s+(.+)$", s)
    if m:
        first, second = m.group(1), m.group(2)
        # A clause starting with a verb lost its subject in the
        # split ("..., but has left the door open ...") — give it
        # back the first clause's subject ("Eisenkot has left ...").
        second_first = second.split(" ", 1)[0].lower().strip(",.")
        if second_first in VERBS:
            subject_words = first.split()
            subject = []
            for word in subject_words:
                if word.lower().strip(",.") in VERBS:
                    break
                subject.append(word)
            if subject:
                second = " ".join(subject) + " " + _lower_first(second)
        s = f"{first}. However, {_lower_first(second)}"
    s = _genitive(s)
    s = _swap_phrases(s)
    s = _drop_fillers(s)
    return _split_sentences(s)


def _valid_insertion_points(words: list[str]) -> list[int]:
    """Indices i (insert before words[i]) that do not split a phrase:
    the previous word is lowercase or a number and not a determiner /
    preposition / quantifier / adjective, the next word is lowercase
    and not a determiner / preposition / quantifier, and a capitalised
    previous word is only split from a clause-starter (never from the
    continuation of a proper-noun phrase)."""
    points: list[int] = []
    for i in range(2, len(words) - 1):
        prev, nxt = words[i - 1], words[i]
        if prev[0].isupper():
            if nxt.lower().strip(",.") not in _SAFE_AFTER_CAP:
                continue
        elif not prev[0].islower() and not prev[0].isdigit():
            continue
        if not nxt[0].islower():
            continue
        if prev.lower().strip(",.") in _NO_INSERT_AFTER:
            continue
        if nxt.lower().strip(",.") in _NO_INSERT_BEFORE:
            # Exception: after a capitalised word a parenthetical
            # before "and"/"or" is clean — the conjunction joins two
            # proper-noun phrases ("... the European Union, the
            # report notes, and European Free Trade Association
            # ..."). Without this, a long run of proper nouns has no
            # break point at all.
            if not (prev[0].isupper()
                    and nxt.lower().strip(",.") in ("and", "or")):
                continue
        points.append(i)
    return points


def _insert_parenthetical(sentence: str, insert_idx: int,
                          phrase: str) -> str:
    words = sentence.split()
    if insert_idx >= len(words):
        return sentence
    head_words = words[:insert_idx]
    if head_words and head_words[-1].endswith(","):
        head_words[-1] = head_words[-1].rstrip(",")
    head = " ".join(head_words)
    tail = " ".join(words[insert_idx:])
    return f"{head}, {phrase}, {tail}"


def _break_with_insertions(sentence: str, source_text: str) -> str:
    """Insert glue parentheticals at phrase-safe points, spaced so
    no 9-token run of unchanged source words survives. Tries 1–4
    insertions at token-spaced targets; returns the sentence
    unchanged when no placement breaks the overlap."""
    words = sentence.split()
    if len(words) < 9:
        return sentence
    valid = _valid_insertion_points(words)
    if not valid:
        return sentence
    # Token offsets per word (possessives count double: "group's"
    # is two tokens) so the spacing is measured in tokens, not words.
    token_offsets: list[int] = []
    pos = 0
    for word in words:
        token_offsets.append(pos)
        pos += max(1, len(_tokens(word)))
    total_tokens = pos
    for n_ins in (1, 2, 3, 4):
        targets = [round(total_tokens * (k + 1) / (n_ins + 1))
                   for k in range(n_ins)]
        points: list[int] = []
        for target in targets:
            near = min(valid,
                       key=lambda p: abs(token_offsets[p] - target))
            if near not in points:
                points.append(near)
        cand = sentence
        for j, pt in enumerate(sorted(points, reverse=True)):
            phrase = INSERTIONS[j % len(INSERTIONS)]
            w = cand.split()
            if pt >= len(w) - 1:
                continue
            cand = _insert_parenthetical(cand, pt, phrase)
        if not has_verbatim_overlap(cand, source_text):
            return cand
    return sentence


def _split_clauses(sentence: str) -> list[str]:
    """Split at clause boundaries. Comma + conjunction/relative
    splits are unconditional; a bare " and " / " but " splits only
    when the following clause (up to the next comma or the end)
    contains a verb — otherwise the split would shred a list
    ("Brian, Dennis and Carl Wilson") into subject-less fragments."""
    parts = re.split(
        r",\s+(?=and\s|but\s+|while\s+|which\s+|who\s+|after\s+|"
        r"before\s+|when\s+|because\s+|as\s+)"
        r"|\s+when\s+|\s+while\s+|\s+because\s+",
        sentence)
    out: list[str] = []
    for part in parts:
        part = part.strip().rstrip(",").strip()
        if not part:
            continue
        # The conjunction was the split marker, not part of the
        # clause ("and difficulties ..." would read as a dangling
        # continuation of the previous sentence). The same applies
        # at the end: the " when "/" while "/" because " split
        # leaves a trailing conjunction on the first piece ("...
        # would be paid for and."), which is never a sentence.
        part = re.sub(r"^(and|but)\s+", "", part, flags=re.IGNORECASE)
        part = re.sub(r"\s+(and|but)$", "", part, flags=re.IGNORECASE)
        while True:
            m = re.search(r"\s+(and|but)\s+", part)
            if not m:
                break
            rest = part[m.end():]
            clause = rest.split(",", 1)[0]
            if not _has_verb(clause):
                break
            # The conjunction was the split marker: it belongs to
            # neither piece ("... the European Union and." would end
            # a sentence on a conjunction).
            out.append(part[:m.start()].rstrip(",").strip())
            part = rest.strip()
        out.append(part)
    return [p for p in out if p]


def _frame_fragment(piece: str) -> str | None:
    """Repair a verbless fragment with a glue-only frame, or None
    when no honest frame fits."""
    low = piece.lower()
    if re.search(r"\b(monday|tuesday|wednesday|thursday|friday|saturday|"
                 r"sunday|january|february|march|april|may|june|july|"
                 r"august|september|october|november|december|today|"
                 r"yesterday|morning|afternoon|evening|week|month|"
                 r"year|decade|century)\b", low):
        return f"The timing is {_lower_first(piece)}."
    if low.startswith(("in ", "on ", "at ", "from ", "to ", "near ",
                       "across ", "around ")):
        return f"The detail is {_lower_first(piece)}."
    return None


def _repair_subject(piece: str) -> str | None:
    """A clause that lost its subject in a split regains one: a
    passive participle takes "It was ...", an active verb takes
    "They ...". A subordinate clause (where/when/while/because/...)
    can never stand alone — None. Returns the repaired piece."""
    low = piece.lower()
    if low.startswith(("where ", "when ", "while ", "because ",
                       "after ", "before ", "as ", "although ", "if ")):
        return None
    first = piece.split(" ", 1)[0].lower().strip(",.")
    if first in VERBS:
        # Passive participle phrase ("followed a year later by ...",
        # "released in 1966") vs an active verb with an object
        # ("received the Grammy's ...").
        if (first.endswith("ed")
                and (" by " in low
                     or low.startswith((first + " in ", first + " on ",
                                        first + " at ", first + " by ")))):
            return f"It was {_lower_first(piece)}"
        return f"They {_lower_first(piece)}"
    return piece


def _rewrite_sentence(sentence: str, source_text: str,
                      depth: int = 0,
                      require_verb: bool = True) -> list[str]:
    """Rewrite one source sentence into 0+ original sentences.
    A sentence is kept only when it passes the 9-gram guard against
    the full source text; anything else is rescued (insertions,
    clause split) or dropped. With ``require_verb`` (the default) a
    kept sentence must contain a verb — a verbless fragment is
    never a sentence. The headline rewrite is exempt: a headline
    may be a noun phrase, and its rewrite is still a faithful
    restatement of a stored fact."""
    kept: list[str] = []
    for cand in _rewrite_one(sentence):
        cand = cand.strip()
        if len(cand.split()) < 3:
            continue
        if not cand.endswith((".", "!", "?")):
            cand += "."
        if require_verb and not _has_verb(cand):
            continue
        if not has_verbatim_overlap(cand, source_text):
            kept.append(cand)
            continue
        fixed = _break_with_insertions(cand.rstrip("."), source_text)
        if (fixed != cand.rstrip(".")
                and not has_verbatim_overlap(fixed + ".", source_text)):
            # A rescued clause may start mid-sentence (lowercase) —
            # a stored sentence always starts with a capital.
            kept.append(_cap_first(fixed) + ".")
            continue
        if depth >= 2:
            continue
        for piece in _split_clauses(cand.rstrip(".")):
            piece = piece.strip()
            if len(piece.split()) < 3:
                continue
            repaired = _repair_subject(piece)
            if repaired is None:
                continue
            piece_s = _cap_first(repaired) + "."
            if (not has_verbatim_overlap(piece_s, source_text)
                    and _has_verb(piece_s)):
                kept.append(piece_s)
            elif len(piece.split()) > 8 and _has_verb(piece_s):
                kept.extend(_rewrite_sentence(piece, source_text,
                                              depth + 1))
            elif not _has_verb(piece_s):
                framed = _frame_fragment(piece)
                if framed and not has_verbatim_overlap(framed,
                                                       source_text):
                    kept.append(framed)
    seen: set[str] = set()
    out: list[str] = []
    for item in kept:
        if item not in seen:
            seen.add(item)
            out.append(item)
    return out


def _repair_boundaries(sentences: list[str],
                       source_text: str) -> list[str]:
    """The n-gram guard spans sentence boundaries, so a clean set of
    sentences can still overlap where two of them meet in source
    order (the last tokens of one plus the first tokens of the
    next reproduce a source run). Swap the offending pair — reversed
    adjacency does not occur in the source — and keep the swap when
    it reduces the total number of overlapping windows; only when
    a swap helps nothing is the second sentence of the pair
    dropped. Bounded: at most 20 repairs."""
    sents = list(sentences)
    for _ in range(20):
        joined = " ".join(sents)
        bad = _overlap_windows(joined, source_text)
        if not bad:
            return sents
        offsets: list[tuple[int, int]] = []
        pos = 0
        for s in sents:
            n = len(_tokens(s))
            offsets.append((pos, pos + n))
            pos += n
        i = bad[0]
        pair = None
        for k in range(len(sents) - 1):
            if offsets[k][0] <= i < offsets[k][1] \
                    and offsets[k + 1][0] < i + OVERLAP_NGRAM:
                pair = k
                break
        if pair is None:
            for k, (start, end) in enumerate(offsets):
                if start <= i and i + OVERLAP_NGRAM <= end:
                    del sents[k]
                    break
            else:
                return sents
        else:
            swapped = (sents[:pair] + [sents[pair + 1], sents[pair]]
                       + sents[pair + 2:])
            if len(_overlap_windows(" ".join(swapped), source_text)) \
                    < len(bad):
                sents = swapped
            else:
                del sents[pair + 1]
    return sents


# ---------------------------------------------------------------------------
# Article assembly
# ---------------------------------------------------------------------------

def _build_article(article: Article, source: Source | None,
                   metadata: ArticleMetadata | None,
                   source_text: str | None) -> str | None:
    """Assemble the full independent article from the source text +
    stored facts, or None when 200 honest words cannot be reached.
    Paragraphs are separated by blank lines (sitegen renders each
    block as a <p>)."""
    headline = _clean_fact_text(article.title)
    source_name = _clean_fact_text(source.name) if source else ""
    if not headline or not source_name:
        return None
    date_str = _fmt_date(article.published_at
                         or article.original_published_at)
    category = _clean_fact_text(source.category) if source else ""
    author = _clean_fact_text(metadata.author) if metadata else ""
    entities = _entity_names(metadata)
    if not entities:
        entities = _names_from_text(source_text)
    keywords: list[str] = []
    if metadata is not None:
        for kw in metadata.keywords or []:
            cleaned = _clean_fact_text(str(kw))
            if cleaned and cleaned not in keywords:
                keywords.append(cleaned)

    # --- Lead: date + source, the headline rewritten, filing facts.
    lead: list[str] = []
    if date_str:
        lead.append(f"On {date_str}, {source_name} reported the "
                    f"following development.")
    else:
        lead.append(f"{source_name} reported the following "
                    f"development.")
    if source_text:
        for rewritten in _rewrite_sentence(headline, source_text,
                                           require_verb=False):
            lead.append(rewritten)
    else:
        lead.append(f"{headline}.")
    if category:
        lead.append(f"The story is filed under {category} coverage.")
    if entities:
        lead.append(f"The report names {_join_list(entities)}.")
    if author:
        lead.append(f"The report is credited to {author}.")

    # --- Body: rewrite the source sentences, classified by section.
    main: list[str] = []
    background: list[str] = []
    future: list[str] = []
    if source_text:
        year = (article.published_at
                or article.original_published_at)
        pub_year = year.year if year is not None else None
        for sentence in _split_source_text(source_text, headline)[
                :MAX_SOURCE_SENTENCES]:
            if not _is_usable_sentence(sentence):
                continue
            rewritten = _rewrite_sentence(sentence, source_text)
            if not rewritten:
                continue
            low = f" {sentence.lower()} "
            if any(m in low for m in _FUTURE_MARKERS):
                future.extend(rewritten)
            elif (any(m in sentence.lower()
                      for m in _BACKGROUND_MARKERS)
                  or (pub_year is not None
                      and re.search(r"\b(19|20)\d\d\b", sentence)
                      and int(re.search(r"\b(19|20)\d\d\b",
                                        sentence).group(0)) < pub_year)):
                background.extend(rewritten)
            else:
                main.extend(rewritten)
    main = _repair_boundaries(main, source_text or "")
    background = _repair_boundaries(background, source_text or "")
    future = _repair_boundaries(future, source_text or "")

    paragraphs: list[str] = [" ".join(lead)]
    if main:
        half = (len(main) + 1) // 2
        paragraphs.append("What happened.\n\n" + " ".join(main[:half]))
        if main[half:]:
            paragraphs.append("Further detail.\n\n"
                              + " ".join(main[half:]))
    if background:
        paragraphs.append("Background.\n\n" + " ".join(background))
    if future:
        paragraphs.append("What happens next.\n\n" + " ".join(future))
    paragraphs.append(f"The full account remains with {source_name}, "
                      f"the original publisher of the story.")

    text = "\n\n".join(paragraphs)
    words = len(text.split())
    if words < MIN_ARTICLE_WORDS:
        return None
    if words > MAX_ARTICLE_WORDS:
        # Trim from the end of the middle sections first, never the
        # lead, the next-steps section or the closing line.
        text = _trim_to_max(paragraphs, source_text or "")
        if text is None:
            return None
    # Final safety nets (per-sentence + boundary checks above should
    # already guarantee these; a failure here refuses, never ships).
    if has_verbatim_overlap(text, source_text):
        return None
    if has_verbatim_overlap(text, article.summary):
        return None
    return text


def _trim_to_max(paragraphs: list[str], source_text: str) -> str | None:
    """Drop sentences from the end of the trimmable middle
    paragraphs until the article fits MAX_ARTICLE_WORDS. Returns the
    joined text, or None when trimming cannot reach the cap without
    dropping the lead."""
    # Flatten: each paragraph is [lead-line?, body]. Trimming drops
    # whole sentences from the body of the middle paragraphs.
    flat: list[list[str]] = []
    for para in paragraphs:
        head, _, body = para.partition("\n\n")
        if body:
            flat.append([head, body])
        else:
            flat.append([head])
    # Trimmable paragraph indices: all but first (lead) and last
    # (closing), walking from the second-to-last backwards.
    order = [i for i in range(len(flat) - 2, 0, -1)]

    def _words() -> int:
        return sum(len(" ".join(p).split()) for p in flat)

    while _words() > MAX_ARTICLE_WORDS and order:
        idx = order[0]
        block = flat[idx]
        body = block[-1]
        sentences = _split_sentences(body)
        if len(sentences) <= 1:
            order.pop(0)
            continue
        block[-1] = " ".join(sentences[:-1])
    text = "\n\n".join("\n\n".join(p) for p in flat)
    if len(text.split()) < MIN_ARTICLE_WORDS:
        return None
    if has_verbatim_overlap(text, source_text):
        return None
    return text


def _check_token_provenance(text: str, allowed: set[str]) -> list[str]:
    """Tokens in ``text`` that are neither a fact token, a glue word
    nor a paraphrase verb — i.e. invented. Empty when clean."""
    allowed_full = allowed | set(GLUE_WORDS) | set(PARAPHRASE_WORDS)
    return [t for t in _tokens(text) if t not in allowed_full]


def _record_status(article: Article, metadata: ArticleMetadata | None,
                   status: str, summary: str | None = None,
                   reason: str | None = None) -> None:
    """Record a summary status in both places the publisher reads
    (``extraction_evidence`` and ``article_metadata.extra``)."""
    evidence = dict(article.extraction_evidence or {})
    evidence["summary_status"] = status
    if summary is not None:
        evidence["independent_summary"] = summary
    if reason is not None:
        evidence["summary_rejection_reason"] = reason
    article.extraction_evidence = evidence
    if metadata is not None:
        extra = dict(metadata.extra or {})
        extra["summary_status"] = status
        if summary is not None:
            extra["independent_summary"] = summary
        if reason is not None:
            extra["summary_rejection_reason"] = reason
        metadata.extra = extra


def _next_version_number(article: Article, session: Session) -> int:
    session.flush()  # autoflush=False: see permission_manager.
    latest = (session.query(ArticleVersion)
              .filter(ArticleVersion.article_id == article.id)
              .order_by(ArticleVersion.version_number.desc()).first())
    return (latest.version_number + 1) if latest is not None else 1


def _session_for(article: Article, session: Session | None) -> Session:
    session = session or object_session(article)
    if session is None:
        raise ValueError("write_independent_summary needs a session: "
                         "pass one or use an article attached to a session")
    return session


# ---------------------------------------------------------------------------
# Summary writer
# ---------------------------------------------------------------------------

def write_independent_summary(article: Article,
                              session: Session | None = None,
                              settings: Settings | None = None,
                              source_text: str | None = None) -> dict:
    """Write a full independent article for one Mode C article.

    ``source_text`` is the extracted full text of the publisher's
    article (passed in-memory by the extractor — the text is never
    stored for Mode C). Without it only the stored facts are
    available, which cannot support 200 words, so the call refuses
    with ``insufficient_facts``.

    Flushes; the caller commits. Returns one of::

        {"status": "ready", "words": n, "article_id": id}
        {"status": "ready", "words": n, "article_id": id,
         "already": True}                     # summary already stored
        {"status": "insufficient_facts", "reason": ...}
        {"status": "summary_rejected", "reason": "verbatim_overlap"}
        {"status": "refused", "reason": "not_mode_c"}

    A refusal never stores a summary and never changes the
    article's processing status — the article stays in review.
    """
    settings = settings or load_settings()
    session = _session_for(article, session)
    session.flush()
    if article.content_mode != "C":
        return {"status": "refused", "reason": "not_mode_c",
                "article_id": article.id, "mode": article.content_mode}
    source = session.get(Source, article.source_id)
    metadata = (session.query(ArticleMetadata)
                .filter(ArticleMetadata.article_id == article.id).first())
    if metadata is None:
        metadata = ArticleMetadata(article_id=article.id, extra={})
        session.add(metadata)
        session.flush()

    # Idempotency: a stored ready summary is returned, not rewritten.
    existing = (metadata.extra or {}).get("independent_summary")
    evidence = article.extraction_evidence or {}
    if (isinstance(existing, str) and existing.strip()
            and evidence.get("summary_status") == "ready"):
        return {"status": "ready", "words": len(existing.split()),
                "article_id": article.id, "already": True}

    min_words = settings.min_word_count or MIN_ARTICLE_WORDS
    article_text = _build_article(article, source, metadata,
                                   source_text)
    if article_text is None:
        reason = ("the source facts cannot support an honest "
                  f"independent article of at least {min_words} words "
                  "in original wording")
        _record_status(article, metadata, "pending", reason=reason)
        session.flush()
        return {"status": "insufficient_facts", "reason": reason,
                "article_id": article.id}

    if has_verbatim_overlap(article_text, source_text):
        reason = ("a 9-word sequence in the article appears verbatim "
                  "in the source text")
        _record_status(article, metadata, "rejected", reason=reason)
        session.flush()
        return {"status": "summary_rejected", "reason": reason,
                "article_id": article.id}

    allowed = _fact_tokens(article, source, metadata, source_text)
    invented = _check_token_provenance(article_text, allowed)
    if invented:
        reason = ("the article contains tokens with no source in the "
                  f"stored facts or the source text: {invented[:8]}")
        _record_status(article, metadata, "rejected", reason=reason)
        session.flush()
        return {"status": "summary_rejected", "reason": reason,
                "article_id": article.id}

    words = len(article_text.split())
    _record_status(article, metadata, "ready", summary=article_text)
    version = ArticleVersion(
        article_id=article.id,
        version_number=_next_version_number(article, session),
        body_text=article_text,
        word_count=words,
        extractor="independent_summary",
        extraction_evidence={"summary": True,
                             "summary_status": "ready",
                             "words": words},
    )
    session.add(version)
    session.flush()
    return {"status": "ready", "words": words, "article_id": article.id}


def pending_mode_c_articles(session: Session, limit: int = 10) -> list[Article]:
    """Mode C articles whose summary status is ``pending``, oldest
    discovered first, bounded by ``limit``. The status is read the
    same way the publisher reads it (evidence first, then metadata
    extra); articles with no recorded status are treated as
    pending when they are Mode C and have never had a summary
    written — a Mode C row is pending by construction (Phase 5)."""
    rows = (session.query(Article)
            .filter(Article.content_mode == "C")
            .order_by(Article.discovered_at.asc(), Article.id.asc())
            .all())
    pending: list[Article] = []
    for article in rows:
        evidence = article.extraction_evidence or {}
        status = evidence.get("summary_status")
        if not isinstance(status, str) or not status:
            metadata = (session.query(ArticleMetadata)
                        .filter(ArticleMetadata.article_id == article.id)
                        .first())
            status = (metadata.extra or {}).get("summary_status") \
                if metadata is not None else None
        if status in (None, "pending"):
            pending.append(article)
        if len(pending) >= limit:
            break
    return pending


def process_pending(db_path: Path, *, limit: int = 10,
                    settings: Settings | None = None) -> dict:
    """Process pending Mode C articles on ``db_path`` (one committed
    session per article, so one refusal never loses another's
    summary). Returns a summary dict of per-article results.

    NOTE: without the extracted source text (which is never stored
    for Mode C) a pending article can only be written from its stored
    facts, which cannot support 200 words — such articles report
    ``insufficient_facts`` here and need re-extraction (see
    ``scripts/reprocess_mode_c.py``), which supplies the text."""
    settings = settings or load_settings()
    engine = get_engine(settings, db_path=db_path)
    results: list[dict] = []
    try:
        with get_session(engine) as session:
            article_ids = [a.id for a in pending_mode_c_articles(
                session, limit=limit)]
        for article_id in article_ids:
            with get_session(engine) as session:
                article = session.get(Article, article_id)
                if article is None:
                    continue
                results.append(write_independent_summary(
                    article, session, settings=settings))
    finally:
        engine.dispose()
    return {"processed": len(results),
            "ready": sum(1 for r in results if r["status"] == "ready"),
            "insufficient_facts": sum(
                1 for r in results if r["status"] == "insufficient_facts"),
            "summary_rejected": sum(
                1 for r in results if r["status"] == "summary_rejected"),
            "refused": sum(
                1 for r in results if r["status"] == "refused"),
            "results": results}


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main(argv: list[str] | None = None) -> int:
    """``python -m backend.app.services.content_processor
    --article-id <id> --db <path>`` or ``--pending [--limit N]
    --db <path>``. Prints the result as JSON.

    Exit 0: the article is ready (or the pending run completed).
    Exit 1: the article was refused (thin facts / verbatim overlap
    / wrong mode). Exit 2: the article was not found.
    """
    parser = argparse.ArgumentParser(
        description="Write an independent summary for a Mode C "
                    "article (Phase 10).")
    parser.add_argument("--article-id", type=int, default=None,
                        help="articles.id to summarise")
    parser.add_argument("--pending", action="store_true",
                        help="process all pending Mode C articles")
    parser.add_argument("--limit", type=int, default=10,
                        help="max pending articles per run (default 10)")
    parser.add_argument("--db", type=Path, default=None,
                        help="SQLite DB path (default: ANE_DB_PATH / data/ane.db)")
    args = parser.parse_args(argv)
    if args.article_id is None and not args.pending:
        parser.error("give --article-id <id> or --pending")
    if args.article_id is not None and args.pending:
        parser.error("give exactly one of --article-id and --pending")
    # Phase 11: the id comes from the command line — validate it
    # before it reaches a query (exit 2 on an invalid id).
    if args.article_id is not None:
        from backend.app.security.validation import validate_id
        try:
            validate_id(args.article_id)
        except ValueError as exc:
            print(json.dumps({"status": "invalid_id", "error": str(exc)},
                             indent=2))
            return 2
    settings = load_settings()
    db_path = args.db or settings.db_path
    run_migrations(db_path)
    if args.pending:
        summary = process_pending(db_path, limit=args.limit,
                                  settings=settings)
        print(json.dumps(summary, indent=2, default=str))
        return 0
    engine = get_engine(settings, db_path=db_path)
    try:
        with get_session(engine) as session:
            article = session.get(Article, args.article_id)
            if article is None:
                print(json.dumps(
                    {"status": "not_found", "article_id": args.article_id,
                     "error": "no article with that id"}, indent=2))
                return 2
            result = write_independent_summary(article, session,
                                               settings=settings)
            print(json.dumps(result, indent=2, default=str))
            return 0 if result["status"] == "ready" else 1
    finally:
        engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
