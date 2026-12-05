"""Source-name scrub (owner order 2026-11-30).

No publisher name may appear in the TEXT of an article on the
site — not in the body, the dek or the summary. Titles stay
exactly as they are (standing owner order: keep the same title).

:func:`scrub_source_names` removes publisher-name mentions from
a text while keeping it readable and grammatical:

* a possessive prefix drops to the name — "CNN's Audie Cornish"
  becomes "Audie Cornish";
* a publisher in subject position becomes a generic role noun —
  "CNN is tracking..." becomes "The broadcaster is tracking...",
  "the Guardian sought..." becomes "the newspaper sought...";
* an attribution clause drops entirely — "according to CNN"
  disappears, "vetted by Guardian US" disappears;
* a publisher in a list drops with its comma — "from BBC News,
  Associated Press, DW News, Robert H Jackson Centre" becomes
  "from Robert H Jackson Centre".

Nothing is invented: no replacement fact is ever written in.
A sentence junction (two mashed feed sentences, e.g. "...and
experts Channel 4 should not air...") gets a full stop and a
capitalised role noun, so the text stays grammatical.

The detector is deliberately conservative: bare "Fox" is a
surname (Martha Lane Fox), bare "Sky" is the sky, bare "AP" /
"DW" are too short to trust, lowercase "guardian" is a common
noun, and bare "The Conversation" is a common phrase. Only the
full publisher forms are matched, and "Guardian" only with a
capital G.

Used in three places: the feed monitor (sitemap meta-description
enrichment), the extract step (``apply_mode`` — Mode B excerpt
and Mode A body, so the rewrite worker's source text is clean
too), and publish (belt-and-braces for rows extracted before
this code deployed). The rewrite validator's pattern list is
the same set, so Mode R can never carry a source name either.

Phase 38 (owner order 2026-12-02): :func:`scrub_dek_leaks`
strips two more leak classes from deks (and any text) — the
WordPress feed footer (``The post ... appeared first on ...``,
which rides in with feed descriptions and is NOT a publisher
name, so the source-name scrub never caught it) and the
rewrite engine's own preamble (the fallback model echoes its
prompt — "I'll keep the rewrite to the supplied facts..." —
and sometimes the article title, before the real body starts).
Both are stripped at ingest/scrub time (feed monitor, extract,
rewrite worker, publish) and at dek-derivation time in the
sitegen, so a stored row that still carries one cannot leak
onto a page. The rules are deliberately narrow: the footer must
sit at the very end of the text, and the meta-text must sit at
the very start — a "rewrite" or an "appeared first on" in the
middle of real news is never touched.
"""

from __future__ import annotations

import re

#: Lowercase substring patterns for the detector / rewrite
#: validator. Deliberately no bare "guardian" (common noun),
#: "fox", "sky", "ap", "dw", "the independent" or "the
#: conversation" — those are ambiguous and would false-fire.
SOURCE_MENTION_PATTERNS = (
    "bbc",
    "cnn",
    "al jazeera",
    "aljazeera",
    "the guardian",
    "guardian news",
    "guardian us",
    "guardian view",
    "guardian australia",
    "guardian uk",
    "associated press",
    "ap news",
    "ap archive",
    "reuters",
    "fox news",
    "al jazeera english",
    "dw news",
    "new york times",
    "washington post",
    "nbc",
    "cbs",
    "abc news",
    "sky news",
    "france 24",
    "euronews",
    "npr",
    "bloomberg",
    "politico",
    "axios",
    "huffpost",
    "usa today",
    "financial times",
    "wall street journal",
    "wsj",
    "the hill",
    "channel 4",
    "cnbc",
    "the conversation weekly",
    "the conversation uk",
    "originally published",
    "read the full story",
)

#: Case-sensitive check for a capital-G "Guardian" (the newspaper).
#: Lowercase "guardian" is a common noun and must NOT match —
#: "their parent or guardian would refuse" is clean.
_GUARDIAN_RE = re.compile(r"\bGuardian\b")

#: Word-boundary regexes for the detector: a plain substring
#: check false-fires ("npr" inside "nonprofit" / "unprecedented",
#: "the hill" inside "the hills"), so every pattern is matched
#: on word boundaries.
_DETECTION_RES = [
    (key, re.compile(
        r"\b" + r"\s+".join(re.escape(w) for w in key.split()) + r"\b"))
    for key in SOURCE_MENTION_PATTERNS
]

#: Publisher key -> generic role noun used when the publisher is
#: the subject of a sentence.
_ROLE = {
    "bbc": "broadcaster",
    "cnn": "broadcaster",
    "al jazeera": "broadcaster",
    "guardian": "newspaper",
    "fox news": "broadcaster",
    "channel 4": "broadcaster",
    "cnbc": "broadcaster",
    "associated press": "news agency",
    "reuters": "news agency",
    "afp": "news agency",
    "nbc": "broadcaster",
    "cbs": "broadcaster",
    "abc news": "broadcaster",
    "sky news": "broadcaster",
    "dw news": "broadcaster",
    "euronews": "broadcaster",
    "france 24": "broadcaster",
    "npr": "broadcaster",
    "new york times": "newspaper",
    "washington post": "newspaper",
    "financial times": "newspaper",
    "wall street journal": "newspaper",
    "the independent": "newspaper",
    "daily mail": "newspaper",
    "usa today": "newspaper",
    "the hill": "newspaper",
    "bloomberg": "news agency",
    "politico": "news outlet",
    "axios": "news outlet",
    "huffpost": "news outlet",
    "the conversation": "news outlet",
    "bbc sport": "sports desk",
}

#: Publisher key -> regex fragment matching its surface forms.
#: Longest forms first so "BBC Sport" wins over "BBC" and
#: "Al Jazeera English" over "Al Jazeera". "Guardian" is
#: case-sensitive (capital G only); acronyms are case-insensitive.
_SURFACE = {
    "bbc sport": r"BBC\s+Sport",
    "al jazeera": r"Al\s+Jazeera(?:\s+English)?",
    "bbc": r"BBC(?:\s+News)?",
    "cnn": r"CNN\s+Underscored|CNN(?:\s+News)?",
    "guardian": r"(?:[Tt]he\s+)?Guardian(?:\s+US|\s+UK|\s+Australia)?",
    "associated press": r"Associated\s+Press|AP\s+News|AP\s+Archive",
    "fox news": r"Fox\s+News",
    "channel 4": r"Channel\s+4(?:\s+news)?",
    "cnbc": r"CNBC",
    "reuters": r"Reuters",
    "afp": r"AFP",
    "nbc": r"NBC",
    "cbs": r"CBS",
    "abc news": r"ABC\s+News",
    "sky news": r"Sky\s+News",
    "dw news": r"DW\s+News",
    "euronews": r"Euronews",
    "france 24": r"France\s+24",
    "npr": r"NPR",
    "new york times": r"New\s+York\s+Times|NYT",
    "washington post": r"Washington\s+Post",
    "financial times": r"Financial\s+Times",
    "wall street journal": r"Wall\s+Street\s+Journal|WSJ",
    "the independent": r"The\s+Independent",
    "daily mail": r"Daily\s+Mail",
    "usa today": r"USA\s+Today",
    "the hill": r"The\s+Hill",
    "bloomberg": r"Bloomberg",
    "politico": r"Politico",
    "axios": r"Axios",
    "huffpost": r"HuffPost",
    "the conversation": r"The\s+Conversation\s+Weekly|The\s+Conversation\s+UK",
}

#: Verbs that put a publisher in subject position when they
#: follow it directly ("CNN is tracking...", "the Guardian
#: sought...", "Channel 4 should..."). Only 3rd-person / past /
#: auxiliary forms: a bare base form ("show", "broadcast") can
#: also be a noun ("the CNN show"), so those only count after
#: "to" (see :data:`_INFINITIVE_VERBS`).
_SUBJECT_VERBS = frozenset("""
    is was has have had will would could can may might must shall
    should did does do said says say told tells asked asks reported
    reports revealed reveals sought seeks called calls urged urges
    announced announces confirmed confirms warned warns found finds
    noted notes wrote writes argued argues claimed claims suggested
    suggests explained explains added adds believes believe thinks
    think expects expect plans plan aims aim hopes hope wants want
    needs need looks looked examines examines covers covers followed
    follows tracked tracks investigating investigates launched launches
    published publishes released releases issued issues decided decides
    ruled rules ordered orders demanded demands refused refuses
    declined declines promised promises insisted insists accused
    accuses denied denies dismissed dismisses rejected rejects
    attacked attacks criticised criticized praised praises thanked
    thanks blamed blames sued sues settled settles negotiated
    negotiates met meets spoke speaks talked talks appeared appears
    joined joins left leaves quit quits resigned resigns retired
    retires died dies won wins lost loses scored scores played plays
    performed performs starred stars interviewed interviews questioned
    questions challenged challenges pressed presses grilled grills
    confronted confronts faced faces took takes gave gives made makes
    got gets became becomes remained remains continued continues
    began begins started starts ended ends finished finishes opened
    opens closed closes moved moves returned returns arrived arrives
    went goes came comes brought brings sent sends showed shows
    offered offers provided provides helped helps supported supports
    opposed opposes backed backs endorsed endorses condemned condemns
    denounced denounces welcomed welcomes celebrated celebrates
    marked marks observed observes highlighted highlights emphasised
    emphasizes stressed stresses underlined underlines pointed points
    maintained maintains contended contends asserted asserts declared
    declares stated states replied replies responded responds
    answered answers admitted admits conceded concedes acknowledged
    acknowledges disclosed discloses vowed vows pledged pledges
    threatened threatens clashed clashes fought fights battled
    battles debated debates sparred spars feuded feuds hosts presents
    anchors moderates broadcasts broadcast airs aired screens
    screened transmits transmitted streams streamed withdraws withdrew
    cancels cancelled postpones postponed delays delayed holds held
    drops dropped cuts cut edits edited produces produced films filmed
    records recorded shoots shot directs directed features featured
    explores explored analyses analyzes analysed analyzed reviews
    reviewed assesses assessed evaluates evaluated compares compared
    contrasts contrasted ranks ranked rates rated lists listed names
    named chooses chose picks picked selects selected
""".split())

#: Base-form verbs that put a publisher in subject position only
#: after "to" ("Channel 4 to withdraw", "Channel 4 not to
#: broadcast") — the "to" disambiguates them from nouns.
_INFINITIVE_VERBS = frozenset("""
    broadcast withdraw air publish show feature screen transmit
    stream cancel postpone delay hold drop cut edit produce make
    film record shoot direct present host anchor moderate interview
    question examine investigate report cover follow track monitor
    look explore analyse analyze review assess evaluate compare
    contrast rank rate list name choose pick select begin start end
    continue resume stop go come take give get become remain move
    return arrive leave open close launch release issue decide rule
    order demand refuse decline promise insist accuse deny dismiss
    reject attack criticise praise thank blame sue settle negotiate
    meet speak talk appear join quit resign retire die win lose
    score play perform star say tell ask reveal seek call urge
    announce confirm warn find note write argue claim suggest
    explain add believe think expect plan aim hope want need
    challenge press grill confront face offer provide help support
    oppose back endorse condemn denounce welcome celebrate mark
    observe highlight emphasise stress underline point maintain
    contend assert declare state reply respond answer admit concede
    acknowledge disclose vow pledge threaten clash fight battle
    debate spar feud
""".split())

#: Words before a publisher that mean the publisher continues the
#: same sentence (reporting verb, preposition, conjunction,
#: participle) — so the role noun stays lowercase. Any other
#: preceding word means two mashed sentences: insert a full stop.
_CONTINUATION_WORDS = frozenset("""
    says said tells told asks asked claims claim argues argued notes
    noted writes wrote added adds according urging calling organising
    organizing asking and but or as on to for by with in of that
    which who after before while when if unless although though
    despite during against between through under over per via from
    into about than then so yet nor
""".split())

#: Words after "on <publisher>" that mean the publisher was a
#: location/preposition phrase ("on Fox News from Shenzhen") —
#: the phrase drops. A verb after it means the publisher is the
#: subject, which the subject rule handles instead.
_ON_FOLLOWERS = frozenset("""
    from at in on to for by with during after before near across
    via through under over between about as when where while and
    but or just hours today yesterday tonight tomorrow now here
    there
""".split())

#: Words after a publisher that are NOT the noun of an
#: attributive phrase ("the Guardian investigation") — pronouns,
#: conjunctions, adverbs — so the article does not survive the
#: drop ("reads the Guardian and..." drops the whole match).
_NON_NOUNS = frozenset("""
    he she it they we you i this that these those who which
    and but or so then now here there today yesterday tomorrow
    also just not never very really already still yet even only
""".split())

#: Words that are never a publisher mention even though they
#: share a surface (checked by the tests, not the scrub).
#: Also the abbreviation set for the sentence splitter: a
#: period after one of these is NOT a sentence end (Phase 8
#: round 3 — the splitter cut "Earth planning date: Friday,
#: Dec. 4, 2026" after "Dec."). Month abbreviations are
#: included so dates never split.
_ABBREV_BEFORE_PERIOD = frozenset({
    "mr", "mrs", "ms", "dr", "st", "vs", "etc", "e.g", "i.e",
    "no", "u.s", "u.k", "u.s.a", "a.m", "p.m",
    "jan", "feb", "mar", "apr", "jun", "jul", "aug", "sep",
    "sept", "oct", "nov", "dec",
})

#: Abbreviations that NEVER end a sentence, for the splitter
#: guard: titles (always followed by a name), "vs.", "e.g."
#: / "i.e." (always followed by the example).
_ALWAYS_ABBREV = frozenset({
    "mr", "mrs", "ms", "dr", "st", "vs", "e.g", "i.e",
})

#: Abbreviations that are a continuation only when a digit
#: follows: months ("Dec. 4"), "U.S."/"U.K." ("U.S. 5th
#: Fleet"), "No." ("No. 5"). Followed by a capital they end
#: the sentence ("in the U.S. The weather"). "a.m."/"p.m."/
#: "etc." are deliberately NOT here — they can end a sentence.
_DIGIT_ABBREV = frozenset({
    "jan", "feb", "mar", "apr", "jun", "jul", "aug", "sep",
    "sept", "oct", "nov", "dec", "u.s", "u.k", "u.s.a", "no",
})

#: Sentence boundary, for the guarded splitter below: a
#: terminator followed by whitespace + a capital / digit /
#: quote / opening bracket.
_SENT_SPLIT_RE = re.compile(r"(?<=[.!?])\s+(?=[\"'\(\[]?[A-Z0-9])")


def _token_before(text: str, pos: int) -> str:
    """Lowercased word ending just before ``pos`` (exclusive),
    with trailing periods stripped (so "U.S." -> "u.s")."""
    before = text[:pos].rstrip()
    if not before:
        return ""
    return before.split()[-1].lower().rstrip(".")


def _is_abbrev_end(text: str, term_pos: int) -> bool:
    """True when the terminator at ``term_pos`` (index of the
    '.'/'!'/'?') belongs to an abbreviation, not a sentence end.
    Titles ("Dr." before a name), "vs.", "e.g."/"i.e." and a
    single initial ("J." before a surname) never end a sentence.
    A month or "U.S."/"No." ends a sentence UNLESS a digit
    follows ("Dec. 4", "U.S. 5th Fleet", "No. 5" stay whole;
    "Dec. It will be cold" and "in the U.S. The weather" split).
    "a.m."/"p.m."/"etc." are NOT guarded — they can end a
    sentence ("It was 3 p.m. The crowd left.")."""
    token = _token_before(text, term_pos)
    if not token:
        return False
    if token in _ALWAYS_ABBREV or len(token) == 1:
        return True
    if token in _DIGIT_ABBREV:
        # First alphanumeric character after the terminator.
        i = term_pos + 1
        while i < len(text) and text[i] in " \t\n\r\"'([“":
            i += 1
        return i < len(text) and text[i].isdigit()
    return False


def split_sentences(text: str) -> list[str]:
    """Split ``text`` into sentences on ``.!?`` + whitespace +
    capital/digit — but NOT after an abbreviation period.
    "Earth planning date: Friday, Dec. 4, 2026" stays one
    sentence; "Dr. Smith arrived. He spoke." splits into two.
    Empty parts are dropped; parts are stripped."""
    if not text:
        return []
    parts: list[str] = []
    start = 0
    for m in _SENT_SPLIT_RE.finditer(text):
        # The terminator sits just before the matched whitespace.
        if _is_abbrev_end(text, m.start() - 1):
            continue
        part = text[start:m.start()].strip()
        if part:
            parts.append(part)
        start = m.end()
    tail = text[start:].strip()
    if tail:
        parts.append(tail)
    return parts


def find_source_mentions(text: str | None) -> list[str]:
    """Publisher keys found in ``text`` (lowercase, sorted,
    deduplicated). Returns ``[]`` for clean text. Case-sensitive
    for "Guardian": lowercase "guardian" (common noun) is not a
    mention, so "their parent or guardian would refuse" is clean
    while "vetted by Guardian US" reports "guardian" and
    "guardian us"."""
    if not text:
        return []
    lowered = text.lower()
    found = {key for key, rx in _DETECTION_RES if rx.search(lowered)}
    if _GUARDIAN_RE.search(text):
        found.add("guardian")
    return sorted(found)


def _capitalise_sentence_starts(text: str, original: str) -> str:
    """Capitalise a word that a removal left at a sentence start.

    Only when the word is NEW there: the first word is capitalised
    only if it differs from the original's first word (a removal
    exposed it), and a word after a full stop only if the exact
    ". <word> <next>" sequence does not appear in the original
    (so a text that already starts lowercase, or a legitimate
    lowercase sentence start, is left alone — a body of repeated
    "word" must come back byte-identical). Abbreviations (U.S.,
    Mr., e.g.) never trigger it, and legitimately lowercase-opening
    words (iPhone, iPad) are left alone."""
    if not text:
        return text
    words = text.split(" ", 1)
    first = words[0]
    # A removal at the very start exposes the next word: it is
    # capitalised. A text that merely starts lowercase (a body of
    # repeated "word", "iPhone...") is left alone.
    leading = original.lstrip()
    starts_with_removal = bool(
        re.match(r"(?:[Tt]he\s+)?" + _all_surfaces_re(), leading)
        or re.match(r"[Aa]cquired for\s+", leading))
    if starts_with_removal and re.fullmatch(r"[a-z]{2,}", first):
        text = first[0].upper() + first[1:] + (
            " " + words[1] if len(words) > 1 else "")

    def _cap(match: re.Match) -> str:
        before = match.group(1)
        space = match.group(2)
        word = match.group(3)
        following = match.group(4) or ""
        # The word before the period: an abbreviation or a single
        # capital (U.S., Dr.) means this is not a sentence start.
        tail = before.rstrip().split()[-1].lower().rstrip(".")
        if tail in _ABBREV_BEFORE_PERIOD or len(tail) == 1:
            return match.group(0)
        if not re.fullmatch(r"[a-z]{2,}", word):
            return match.group(0)
        # Only a NEW sentence start: the original text must not
        # already contain this ". <word> <next>" sequence.
        if ("." + space + word + following) in original:
            return match.group(0)
        return before + space + word[0].upper() + word[1:] + following

    return re.sub(r"(.{1,80}?\.)(\s+)([a-z]{2,})(\s+\S+)?", _cap,
                  text)


def _cleanup(text: str, original: str) -> str:
    """Fix the punctuation left behind by a removal: orphaned
    commas, doubled punctuation, trailing dashes, double spaces.
    Runs until stable, then capitalises sentence starts that a
    removal created (``original`` is the pre-scrub text)."""
    for _ in range(5):
        new = text
        new = re.sub(r",\s*,", ",", new)
        new = re.sub(r",\s*\.", ".", new)
        new = re.sub(r"\s+and\s*\.", ".", new)
        new = re.sub(r"\s+from\s*\.", ".", new)
        # A comma left directly after a preposition is an orphan
        # from a removed list item ("from , Robert..." -> "from
        # Robert..."); a comma never legitimately follows one.
        # The comma must be spaced off ("from ,"), so a real
        # list comma ("work for, consult", "traveling to, from")
        # is untouched.
        new = re.sub(
            r"\b(from|of|by|to|at|in|on|for|with|and)\s+,", r"\1",
            new)
        new = re.sub(r"\s+,", ",", new)
        new = re.sub(r"\s+\.", ".", new)
        new = re.sub(r"\s+([!?;:])", r"\1", new)
        new = re.sub(r"[ \t]+", " ", new)
        if new == text:
            break
        text = new
    # A standalone dash at the end of a line is a leftover
    # separator ("...deals and sales –\nCyber Monday..."); a
    # hyphen attached to a word ("well-\nknown") is untouched.
    text = re.sub(r"\s[–—][ \t]*\n", "\n", text)
    text = re.sub(r"\s*[–—-]\s*$", "", text)
    text = text.strip()
    text = re.sub(r"^[,;]\s*", "", text)
    return _capitalise_sentence_starts(text, original)


def _surf(key: str) -> str:
    """One publisher's surface regex, grouped — so a prefix or a
    suffix concatenated around it applies to every alternative.
    (An ungrouped ``A|B`` would let a suffix bind only to ``B``.)"""
    return "(?:" + _SURFACE[key] + ")"


def _all_surfaces_re() -> str:
    """One alternation over every publisher surface, longest
    first."""
    order = sorted(_SURFACE, key=lambda k: -len(_SURFACE[k]))
    return "(?:" + "|".join(_SURFACE[k] for k in order) + ")"


def scrub_source_names(text: str | None) -> tuple[str, list[str]]:
    """Remove publisher-name mentions from ``text``.

    Returns ``(cleaned_text, removed_keys)`` — the cleaned text
    and the publisher keys that were actually removed (the
    mentions found in the original minus any that survive, so a
    missed phrase is never reported as removed). ``None`` in
    gives ``(None, [])``; clean text comes back unchanged."""
    if not text:
        return text, []
    started_with_conj = bool(
        re.match(r"^(and|or|but)\b", text, re.IGNORECASE))
    out = text

    # --- 1. Possessive: "CNN's Audie Cornish" -> "Audie Cornish".
    # The full publisher surface must precede the apostrophe, so
    # "Martha Lane Fox's" (bare Fox) is untouched.
    for key in _SURFACE:
        pat = re.compile(r"\b" + _surf(key) + r"['\u2019]s\s+")
        out = pat.sub("", out)

    # --- 2. Attribution clauses: drop the whole clause.
    # "according to CNN, ..." -> "..."; "vetted by Guardian US"
    # -> ""; "Acquired for the BBC, the princess's..." -> the
    # princess's... (the dangling credit line goes whole). The
    # optional possessive covers "by CNN Underscored's gift
    # guide editor" -> "gift guide editor".
    for lead, tail in (
        (r"[Aa]ccording to\s+", r",?\s*"),
        (r"[Aa]s reported by\s+", r",?\s*"),
        (r"[Rr]eported by\s+", r""),
        (r"[Vv]etted by\s+", r""),
        (r"[Ss]urveyed by\s+", r""),
        (r"[Pp]er\s+", r""),
        (r"[Vv]ia\s+", r""),
        (r"[Bb]y\s+", r""),
        (r"[Aa]cquired for\s+", r",?\s*"),
    ):
        pat = re.compile(
            r"\b" + lead + r"(?:[Tt]he\s+)?" + _all_surfaces_re()
            + r"(?:['\u2019]s)?" + tail)
        out = pat.sub("", out)

    # --- 3. "tells / told <publisher>" -> "says" / "said".
    for verb, repl in (("tells", "says"), ("told", "said")):
        for cap, rep in ((verb, repl), (verb.capitalize(),
                                        repl.capitalize())):
            pat = re.compile(
                r"\b" + cap + r"\s+(?:[Tt]he\s+)?"
                + _all_surfaces_re() + r"\b")
            out = pat.sub(rep, out)

    # --- 4. "The Conversation Weekly podcast" -> "a podcast";
    # "at The Conversation UK" -> ""; remaining
    # "The Conversation Weekly" -> "the podcast".
    out = out.replace("The Conversation Weekly podcast", "a podcast")
    out = re.sub(r"\s+at\s+The\s+Conversation\s+UK\b", "", out)
    out = re.sub(r"The\s+Conversation\s+Weekly\b", "the podcast", out)
    out = re.sub(r"The\s+Conversation\s+UK\b", "", out)

    # --- 5. "CNN Underscored" (+ possessive) -> "".
    out = re.sub(r"\bCNN\s+Underscored(?:['\u2019]s)?\s+", "", out)

    # --- 6. "BBC Sport" -> the sports desk.
    out = re.sub(r"\bBBC\s+Sport\b", "the sports desk", out)

    # --- 7. "on <publisher> " before a preposition/adverb, or
    # before punctuation / end of text: drop the phrase.
    # "in an exclusive live interview on Fox News from Shenzhen"
    # -> "...interview from Shenzhen". The same for "to", "with"
    # and "for" ("speaks to CNN about his visits" -> "speaks
    # about his visits"). "from" is deliberately NOT in the list:
    # it introduces publisher lists ("Newsclips ... from BBC News,
    # Associated Press, ..."), which the list-aware drop in
    # phase 9 handles.
    follower_alt = "|".join(sorted(_ON_FOLLOWERS))
    for pat in (
        re.compile(r"\bon\s+(?:[Tt]he\s+)?" + _all_surfaces_re()
                   + r"\s+(?=(?:" + follower_alt + r")\b)"),
        re.compile(r"\bon\s+(?:[Tt]he\s+)?" + _all_surfaces_re()
                   + r"(?=[.,;!?]|$)"),
        re.compile(r"\b(?:to|with|for)\s+(?:[Tt]he\s+)?"
                   + _all_surfaces_re()
                   + r"\s+(?=(?:" + follower_alt + r")\b)"),
        re.compile(r"\b(?:to|with|for)\s+(?:[Tt]he\s+)?"
                   + _all_surfaces_re()
                   + r"(?=[.,;!?]|$)"),
    ):
        out = pat.sub("", out)

    # --- 8. Subject position: publisher + verb -> role noun.
    # "CNN is tracking" -> "The broadcaster is tracking";
    # "the Guardian sought" -> "the newspaper sought";
    # "experts Channel 4 should" -> "experts. The broadcaster
    # should" (two mashed sentences get a full stop);
    # "urging Channel 4 to withdraw" -> "urging the broadcaster
    # to withdraw" (the "to" + base verb is the infinitive form).
    verb_alt = "|".join(sorted(_SUBJECT_VERBS))
    inf_alt = "|".join(sorted(_INFINITIVE_VERBS))
    adverb = r"(?:(?:not|never|also|just)\s+)?"
    for key in sorted(_SURFACE, key=lambda k: -len(_SURFACE[k])):
        if key == "bbc sport":
            continue
        role = _ROLE[key]
        pat = re.compile(
            r"\b(?:[Tt]he\s+)?" + _surf(key)
            + r"(?=\s+" + adverb + r"(?:" + verb_alt + r")\b"
            + r"|\s+" + adverb + r"to\s+(?:" + inf_alt + r")\b)")

        def _role_repl(match: re.Match, _role=role) -> str:
            before = out[:match.start()].rstrip()
            if not before or before.endswith(
                    (".", "!", "?", "\u201c", '"', "(", "[", "\u2014",
                     "\u2013")):
                return "The " + _role
            if before.endswith((",", ";", ":")):
                return "the " + _role
            last = re.split(r"\s+", before)[-1].strip(",;:)").lower()
            if last in _CONTINUATION_WORDS:
                return "the " + _role
            return ". The " + _role

        out = pat.sub(_role_repl, out)

    # --- 9. Generic drop (list-aware): whatever is left.
    # "BBC Young Sports Personality" -> "Young Sports Personality";
    # "Zelenskyy's Al Jazeera interview" -> "Zelenskyy's interview";
    # a list item drops with its comma or its "and".
    for key in sorted(_SURFACE, key=lambda k: -len(_SURFACE[k])):
        if key == "bbc sport":
            continue
        surf = _surf(key)
        # (a) item followed by a comma: "BBC News, Associated..."
        out = re.sub(r"\b(?:[Tt]he\s+)?" + surf + r",\s+", "", out)
        # (b) last item: "..., Channel 4 news and Al Jazeera
        # English." -> "... and Al Jazeera English." drops whole.
        out = re.sub(
            r"(?:,\s+and\s+|\s+and\s+)(?:[Tt]he\s+)?" + surf
            + r"(?=[.,;!?]|$)", "", out)
        # (c) middle item after a comma: "..., AP Archive, ..."
        out = re.sub(
            r",\s+(?:[Tt]he\s+)?" + surf
            + r"(?=,\s+|\s+and\s+|[.,;!?]|$)", "", out)
        # (d) bare: "Guardian investigation" -> "investigation".
        # When the match carried its article ("the Guardian
        # investigation", "the BBC story") and a noun follows,
        # the article stays: "the investigation", "the story".
        # Otherwise the whole match drops.
        def _bare_repl(match: re.Match) -> str:
            matched = match.group(0)
            if not matched[:4].lower().startswith("the "):
                return ""
            rest = out[match.end():].lstrip()
            nxt = re.split(r"\s+", rest, 1)[0] if rest else ""
            nxt = nxt.strip(",;:.!?\"'“”()[]")
            if (nxt and re.fullmatch(r"[A-Za-z][a-z]+", nxt)
                    and nxt.lower() not in _SUBJECT_VERBS
                    and nxt.lower() not in _CONTINUATION_WORDS
                    and nxt.lower() not in _NON_NOUNS):
                return "the"
            return ""

        out = re.sub(r"\b(?:[Tt]he\s+)?" + surf + r"\b", _bare_repl,
                     out)

    out = _cleanup(out, text)
    # A leading "and"/"or"/"but" is an orphan from a removed
    # publisher, unless the original text started with one.
    if not started_with_conj:
        out = re.sub(r"^(and|or|but)\s+", "", out, flags=re.IGNORECASE)
        out = (_capitalise_sentence_starts(out, text)
               if out else out)
    original = find_source_mentions(text)
    remaining = find_source_mentions(out)
    removed = sorted(set(original) - set(remaining))
    return out, removed


# ---------------------------------------------------------------------------
# Dek leaks (Phase 38, owner order 2026-12-02)
# ---------------------------------------------------------------------------
# Two leak classes that are NOT publisher names, so the scrub
# above never caught them — found live on usnews7.com 2026-12-02:
#
# 1. WordPress feed footer. A feed description ends
#    "... […] The post {TITLE} appeared first on {SITE}."
#    — the "[…]" is the excerpt cut marker, the tail is the
#    feed's own credit line. It rides into ``article.summary``
#    (the dek for Mode A/B) at ingest. Four published rows
#    carried it (Trump Accounts, Permitting Reform, Nominations,
#    Bipartisan Victory).
# 2. Rewrite-engine preamble. The fallback rewriter echoes its
#    prompt before the real body — "Anthropic's announcement is
#    the focus; I'll keep the rewrite to the supplied facts and
#    the requested format." — and sometimes the article title
#    right after it ("... | First Thing"). The Mode R dek is the
#    first sentence of the rewrite body, so the preamble IS the
#    dek — and the opening body paragraph too (article 2114,
#    Anthropic, showed it twice).
#
# Both rules are position-locked: the footer must sit at the
# very END of the text, the preamble at the very START. A
# "rewrite" or an "appeared first on" in the middle of real
# news is never touched (checked by the tests).

#: WordPress feed footer, anchored at the end of the text. The
#: title between "The post" and "appeared first on" may contain
#: periods ("U.S.", "Dr.") so it is matched with a bounded
#: ``.{0,400}?`` rather than a sentence pattern; the site name
#: after it is at most ~200 chars. The match runs to the end of
#: the string, so an "appeared first on" mid-text is untouched.
_FEED_FOOTER_RE = re.compile(
    r"\s*The post\b.{0,400}?appeared first on\b.{0,200}?\.?\s*$",
    re.IGNORECASE | re.DOTALL)

#: Trailing WordPress excerpt marker, left behind once the
#: footer above is gone ("...under […]" — the "[…]" is where
#: the feed cut the excerpt). The bare "…" our own cap appends
#: is NOT stripped: it marks our own truncation, not a leak.
_TRAILING_EXCERPT_RE = re.compile(r"\s*\[(?:\u2026|\.\.\.)\]\s*$")

#: Trailing "Continue reading…" feed tail (#54 META-160,
#: 2026-12-03): the Guardian's Photos-of-the-day feed ends its
#: description with "Continue reading…" after the real dek, and
#: the Phase 38 scrub missed it — two live deks (and their meta
#: descriptions) ended with it. Position-locked at the very end
#: of the text, like the feed footer: a "Continue reading" in
#: the middle of real news is never touched.
_CONTINUE_READING_RE = re.compile(
    r"\s*Continue reading(?:\.\.\.|\u2026)?\s*$", re.IGNORECASE)

#: A feed description that is a stub, not a dek (#54): "This is
#: a breaking news story." carries no news, and using it as a
#: meta description duplicated it across pages. Only the whole
#: text matches (after stripping) — a sentence that merely
#: contains the phrase inside a real dek is untouched.
_STUB_DEK_RE = re.compile(
    r"^(?:this is a breaking news story|breaking news story"
    r"|breaking news|more to follow)\.?\s*$", re.IGNORECASE)

#: Rewriter preamble markers — the model's own words about the
#: rewriting task. Only ever matched in the FIRST sentence
#: (see :func:`_strip_leading_meta`): "rewrite" as a news noun
#: ("a rewrite of the bill") never matches any of these.
_META_MARKERS = (
    r"i['\u2019]ll keep the rewrite\b",
    r"i will keep the rewrite\b",
    r"i['\u2019]ll rewrite\b",
    r"i will rewrite\b",
    r"here['\u2019]s (?:the |a )?rewrit(?:e|ten)\b",
    r"here is (?:the |a )?rewrit(?:e|ten)\b",
    r"below is (?:the |a )?rewrit(?:e|ten)\b",
    r"the following is (?:a )?rewrit(?:e|ten)\b",
    r"rewrite to the supplied facts\b",
    r"supplied facts\b",
    # #36 pre-publish gate phrase: the fallback model opens with
    # "The source provides only a brief description..." — the
    # 2348 preamble (which also matches "I'll keep the rewrite",
    # so this is the belt-and-braces leg for variants that do
    # not carry the keep-the-rewrite clause).
    r"the source provides\b",
    r"announcement is the focus\b",
    # Phase 8 round 3 — rewriter hedging/refusal sentences that
    # ship as the first sentence of a Mode B rewrite (and so as
    # the excerpt/dek, because a rewritten Mode B ships as
    # effective mode R): "The source cuts off mid-sentence…",
    # "The supplied material does not contain…", etc.
    r"the source cuts off mid-sentence\b",
    r"the source ends mid-sentence\b",
    r"the supplied material does not contain\b",
    r"the source has conflicting timing references\b",
    r"i['\u2019]ll avoid adding\b",
    r"i['\u2019]ll avoid fabricating\b",
    r"i['\u2019]ll use only the complete facts\b",
)

#: A leading sentence containing a meta marker, through its
#: sentence-ending punctuation. The ``[^.!?]`` runs cannot cross
#: a sentence boundary, so a marker in a LATER sentence never
#: fires — only a preamble at the very start is stripped.
_META_LEAD_RE = re.compile(
    r"^\s*(?:[^.!?]{0,400}?)"
    r"(?:" + "|".join(_META_MARKERS) + r")"
    r"[^.!?]{0,400}?[.!?]\s*",
    re.IGNORECASE | re.DOTALL)

#: Sentence ends, for trimming a text that a strip left
#: mid-sentence: a terminator followed by a capital / digit /
#: quote / opening bracket, by a line break (a paragraph end
#: is a sentence end even when the next paragraph starts
#: lowercase), or by the end of the string.
_SENT_END_RE = re.compile(
    r"[.!?](?=\s+[A-Z0-9\"'\u201c(]|\s*\n|\s*$)")


def find_dek_leaks(text: str | None,
                   title: str | None = None) -> list[str]:
    """Leak kinds present in ``text`` (sorted, deduplicated).

    ``feed_footer`` — a "The post ... appeared first on ..."
    tail at the end; ``rewrite_meta`` — a rewriter preamble
    (meta sentence) at the start; ``trailing_ellipsis`` — a
    "[…]" excerpt marker at the end; ``continue_reading`` — a
    "Continue reading…" feed tail at the end (#54); ``stub_dek``
    — the whole text is a stub ("This is a breaking news
    story.", #54). Returns ``[]`` for clean text. ``None`` in
    gives ``[]``.

    A bare title echo (the text starting with its own title
    on a line) is deliberately NOT reported: the dek is
    derived through ``split_rewrite``, which already drops a
    leading line that exactly equals the title, so the echo
    never reaches a dek. (``scrub_dek_leaks`` still strips
    it for new rewrites, as harmless cleanup.)"""
    if not text:
        return []
    found = set()
    if _FEED_FOOTER_RE.search(text):
        found.add("feed_footer")
    if _TRAILING_EXCERPT_RE.search(text):
        found.add("trailing_ellipsis")
    if _META_LEAD_RE.search(text):
        found.add("rewrite_meta")
    if _CONTINUE_READING_RE.search(text):
        found.add("continue_reading")
    if _STUB_DEK_RE.search(text.strip()):
        found.add("stub_dek")
    return sorted(found)


def _strip_leading_meta(text: str, title: str | None) -> str:
    """Strip a rewriter preamble from the START of ``text``:
    leading meta sentences, then a leading title echo (a line
    that IS the article title, followed by a newline — the
    rewrite echoed its own headline). Loops: a preamble can
    stack a meta sentence and a title echo in either order.
    Anything that is not at the very start is left alone."""
    for _ in range(4):
        new = _META_LEAD_RE.sub("", text, count=1)
        if title:
            stripped = new.lstrip()
            if stripped.startswith(title):
                rest = stripped[len(title):]
                if rest.startswith(("\n", "\r")):
                    new = rest.lstrip()
        if new == text:
            break
        text = new
    return text


def _trim_to_last_sentence(text: str) -> str:
    """Cut a text that ends mid-sentence back to its last
    complete sentence. Only used after a strip (footer / "[…]")
    left a fragment: a text that already ends with terminal
    punctuation comes back unchanged, and a text with no
    sentence boundary at all is left as-is rather than emptied."""
    if not text:
        return text
    if text.rstrip().endswith(
            (".", "!", "?", "\u201d", '"', ")", "]")):
        return text
    # A terminator after an abbreviation ("Dec." before "4") is
    # not a sentence end — without the guard a trim would cut a
    # date down to "…Dec." (Phase 8 round 3).
    ends = [m.end() for m in _SENT_END_RE.finditer(text)
            if not _is_abbrev_end(text, m.start())]
    if not ends:
        return text
    return text[:ends[-1]].rstrip()


#: A blog-feed summary that runs byline + date + lede together
#: with no breaks ("Written by Michelle Minitti, MAHLI Deputy
#: Principal Investigator Earth planning date: Friday, Dec. 4,
#: 2026 When Curiosity …"). The feed strips the HTML structure,
#: so the breaks must be restored (Phase 8 round 3, triage A8.2).
_RUNON_DATE_RE = re.compile(
    r"Earth planning date:\s*"
    r"(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun)[a-z]*,?\s+"
    r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?\s+"
    r"\d{1,2},?\s+\d{4}",
    re.IGNORECASE)


def _break_runon_dek(text: str) -> str:
    """Restore sentence breaks in a feed summary that runs a
    byline, a date line and the lede together with no
    punctuation between them. Only fires on the "Written by …
    Earth planning date: …" shape; anything else comes back
    unchanged. The parts are the text's own words — nothing is
    invented, only ". " is inserted at the two joins."""
    if not text.lstrip().lower().startswith("written by"):
        return text
    m = _RUNON_DATE_RE.search(text)
    if m is None:
        return text
    # Break before the date line, if the byline does not already
    # end with terminal punctuation.
    head, tail = text[:m.start()], text[m.start():]
    if head and not head.rstrip().endswith((".", "!", "?", ":", ";")):
        text = head.rstrip() + ". " + tail
        m = _RUNON_DATE_RE.search(text)
        if m is None:
            return text
    # Break after the date (year), if the lede follows directly.
    after = text[m.end():]
    if after.startswith(" ") and len(after) > 1 and after[1].isupper():
        text = text[:m.end()] + "." + after
    return text


def scrub_dek_leaks(text: str | None,
                    title: str | None = None) -> str:
    """Strip dek leaks from ``text``.

    Removes, in order: a WordPress feed footer tail
    ("The post ... appeared first on ...") at the end, the
    "[…]" excerpt marker it leaves behind, a "Continue
    reading…" feed tail at the end (#54), and a rewriter
    preamble (meta sentences + title echo) at the start. A text
    that IS a stub dek ("This is a breaking news story.") comes
    back empty (#54) — the dek derivation falls back to the
    first real body sentence instead of shipping the stub.
    When a strip leaves the text ending mid-sentence it is
    trimmed back to its last complete sentence. A text with no
    leak comes back unchanged (``None`` in gives ``None``).

    ``title`` is the article's title: only used to recognise
    a leading title echo in a rewrite. It is never written
    into the text."""
    if not text:
        return text
    if _STUB_DEK_RE.search(text.strip()):
        return ""
    out = text
    stripped = False
    new = _FEED_FOOTER_RE.sub("", out)
    if new != out:
        stripped = True
        out = new
    new = _TRAILING_EXCERPT_RE.sub("", out)
    if new != out:
        stripped = True
        out = new
    new = _CONTINUE_READING_RE.sub("", out)
    if new != out:
        stripped = True
        out = new
    new = _strip_leading_meta(out, title)
    if new != out:
        stripped = True
        out = new
    out = out.strip()
    if stripped:
        out = _trim_to_last_sentence(out)
    # A feed summary that runs byline + date + lede together
    # ("Written by … Earth planning date: … When …") gets its
    # sentence breaks restored (Phase 8 round 3, triage A8.2).
    out = _break_runon_dek(out)
    return out
