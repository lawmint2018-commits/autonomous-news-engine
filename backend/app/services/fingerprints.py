"""Content fingerprinting for the Autonomous News Engine (Phase 4).

Three fingerprints, three different jobs. They are not interchangeable
— each covers a different thing and each is used at a different stage:

1. **Exact fingerprint** (:func:`exact_fingerprint`) — SHA-256 of
   ``normalized_canonical_url + "\\n" + normalized_title``, where the
   title is lowercased, whitespace-collapsed and punctuation-stripped
   (:func:`normalize_title`). It covers *identity*: where the article
   lives (its normalised URL) plus what it is called (its headline).
   Used at discovery time, when no body text exists yet, as the
   primary exact-dedup key (stored in ``articles.fingerprint``, which
   is UNIQUE). It changes when the normalised URL changes or when the
   headline changes beyond case, whitespace or punctuation — and it
   does NOT change for a case-only, whitespace-only or
   punctuation-only headline edit.

   Note: this differs from the Phase 3 fingerprint
   (``title.strip().lower() + "\\n" + canonical_url`` — title first,
   no punctuation stripping, no whitespace collapsing). Rows written
   by Phase 3 keep their Phase 3 fingerprints; exact dedup of those
   rows still works through the ``(source_id, canonical_url)`` /
   ``normalized_url`` checks in
   :mod:`backend.app.services.duplicate_detector`, which do not depend
   on the fingerprint value. A future migration that rewrites stored
   fingerprints to the Phase 4 form must follow the normalisation
   stability rule (see ``url_normalizer``).

2. **Text fingerprint** (:func:`text_fingerprint`) — SHA-256 of the
   normalised body text (lowercased, whitespace-collapsed by
   :func:`normalize_body_text`; punctuation is NOT stripped here, so a
   body edit that only re-punctuates still counts as a change).
   It covers *the stored body text* and nothing else. It is None until
   a body exists, so it is never used at discovery time. It is used
   after extraction, as ``articles.content_hash``: to detect that a
   re-extraction changed the body, and to spot the same body text
   served under a different URL. A headline-only change does not
   change it; a body change does.

3. **Headline token set** (:func:`headline_tokens`) — the lowercased,
   stopword-stripped word set of the headline, for similarity. It
   covers *what the headline is about*, as a set (order-insensitive).
   Used only by near-duplicate detection
   (:func:`jaccard_similarity` / :func:`headline_similarity`): two
   headlines about the same event share most of their significant
   tokens even when the wording differs. A token set never, on its
   own, deletes or merges anything — see ``duplicate_detector``.

All functions here are deterministic and pure: no network, no clock,
no database access.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata

# ---------------------------------------------------------------------------
# Stopwords — function words and reporting verbs that carry no event
# identity. Content words (including "new", "us", "uk", numbers and
# proper nouns) are kept: stripping them would conflate different
# events ("new prime minister" vs "prime minister" must stay distinct
# at the token level; the similarity threshold does the grouping).
# ---------------------------------------------------------------------------

STOPWORDS = frozenset({
    "a", "an", "the",
    "and", "or", "but", "if", "then", "else", "when", "while",
    "of", "to", "in", "on", "at", "by", "for", "with", "from", "as",
    "into", "over", "under", "after", "before", "between", "through",
    "during", "against", "without", "within", "upon", "per", "via",
    "is", "are", "was", "were", "be", "been", "being",
    "has", "have", "had", "do", "does", "did",
    "it", "its", "this", "that", "these", "those", "there", "here",
    "he", "she", "they", "we", "you", "i", "his", "her", "their",
    "our", "your", "my", "him", "them",
    "not", "no", "nor", "so", "too", "very", "just", "only", "also",
    "than", "then", "up", "down", "out", "off", "about",
    "who", "whom", "whose", "which", "what", "why", "how",
    # Reporting verbs: "X says Y" vs "X said Y" is the same event.
    "says", "said", "say", "tells", "told", "announces", "announced",
})

_TOKEN_RE = re.compile(r"\w+", re.UNICODE)


def normalize_title(title: str | None) -> str:
    """Normalise a headline for fingerprinting: lowercase, strip all
    punctuation (any Unicode punctuation character), collapse
    whitespace, strip ends. ``"Hello, World!"`` → ``"hello world"``;
    ``"O'Donnell"`` → ``"odonnell"``."""
    if not title:
        return ""
    lowered = str(title).lower()
    no_punct = "".join(
        ch for ch in lowered
        if not unicodedata.category(ch).startswith("P")
    )
    return re.sub(r"\s+", " ", no_punct).strip()


def normalize_body_text(text: str | None) -> str:
    """Normalise body text for the text fingerprint: lowercase and
    collapse whitespace. Punctuation is deliberately KEPT here (unlike
    :func:`normalize_title`), so a re-punctuated body still counts as
    a changed body."""
    if not text:
        return ""
    return re.sub(r"\s+", " ", str(text).lower()).strip()


def exact_fingerprint(normalized_url: str, title: str | None) -> str:
    """Exact-dedup key: SHA-256 of
    ``normalized_url + "\\n" + normalized_title``.

    ``normalized_url`` must already be the output of
    :func:`backend.app.services.url_normalizer.normalize_url` — passing
    a raw URL here would silently fork the dedup key.
    """
    material = f"{normalized_url or ''}\n{normalize_title(title)}"
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def text_fingerprint(body_text: str | None) -> str | None:
    """Body-text key: SHA-256 of the normalised body, or None when no
    body text exists yet (discovery time)."""
    normalized = normalize_body_text(body_text)
    if not normalized:
        return None
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def headline_tokens(title: str | None) -> frozenset[str]:
    """Significant tokens of a headline: lowercased words, stopwords
    removed, single-character tokens dropped (except digits, which can
    identify an event — "GTA 6", "COP30")."""
    if not title:
        return frozenset()
    tokens = set()
    for token in _TOKEN_RE.findall(str(title).lower()):
        if token in STOPWORDS:
            continue
        if len(token) < 2 and not token.isdigit():
            continue
        tokens.add(token)
    return frozenset(tokens)


def jaccard_similarity(a: frozenset[str], b: frozenset[str]) -> float:
    """Jaccard similarity of two token sets: |A∩B| / |A∪B|.

    0.0 when either set is empty (an empty headline carries no signal,
    so it is never "similar" to anything — including another empty
    headline)."""
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def headline_similarity(title_a: str | None, title_b: str | None) -> float:
    """Jaccard similarity of two headlines' token sets."""
    return jaccard_similarity(headline_tokens(title_a),
                              headline_tokens(title_b))


def shared_tokens(title_a: str | None, title_b: str | None) -> frozenset[str]:
    """Significant tokens shared by two headlines (empty when either
    headline has no significant tokens)."""
    return headline_tokens(title_a) & headline_tokens(title_b)


# ---------------------------------------------------------------------------
# Same-event fingerprint (#51 CLUSTER-1PAGE, 2026-12-03)
# ---------------------------------------------------------------------------
# One page per cluster: two stories about the SAME event must not
# publish as two separate articles (live failures: the Kim pair,
# identical titles published twice; five Warren Buffett death
# reports split across World and Business). The exact fingerprint
# above cannot see this — different publishers, different URLs,
# different wording — so the event fingerprint keys on what makes
# an event the same event:
#
# * the capitalised names in the headline ("Warren Buffett",
#   "Kim Jong Un", "Beijing") — the people/places the story is
#   about; and
# * the event verb ("dies", "resigns", "wins", "arrested") —
#   canonicalised so "dies" and "died" are the same event.
#
# Two headlines are the same event when their lead name and event
# verb match ("Warren Buffett" + "dies", whatever else the headline
# also names), or when their normalised titles are identical, or
# when their headline Jaccard similarity is at/above the
# near-duplicate threshold — in every case only within the 48-hour
# window.
# The fingerprint itself is a hash of the dated core, so it can
# be stored (article_metadata.extra["event_fingerprint"]) and
# grouped on; :func:`same_event` is the window-aware comparison
# used by the publish gate (a same-dated core across a midnight
# boundary still matches — the date bucket alone must not split
# one event in two).
#
# Deliberately NOT matched here: a tribute, a profile, or an
# analysis of the same person ("Warren Buffett was the
# anti-Jensen Huang", "Obama and Clinton lead tributes...") —
# different names in the core, or no event verb — is a different
# angle, not the same event report, and stays its own article.

#: Event verbs, canonicalised: every variant maps to one event.
#: Reporting verbs ("says", "said") are deliberately absent — two
#: stories in which someone "says" something are not one event.
_EVENT_VERB_CANON = {
    "die": "die", "dies": "die", "died": "die", "dead": "die",
    "death": "die", "killed": "kill", "kills": "kill",
    "killing": "kill", "murdered": "kill", "murder": "kill",
    "shot": "shoot", "shooting": "shoot", "shoots": "shoot",
    "resign": "resign", "resigns": "resign", "resigned": "resign",
    "resignation": "resign", "quits": "resign", "quit": "resign",
    "win": "win", "wins": "win", "won": "win", "victory": "win",
    "lose": "lose", "loses": "lose", "lost": "lose", "defeat": "lose",
    "arrest": "arrest", "arrested": "arrest", "arrests": "arrest",
    "charge": "charge", "charged": "charge", "charges": "charge",
    "convicted": "convict", "convict": "convict",
    "crash": "crash", "crashes": "crash", "crashed": "crash",
    "quake": "quake", "earthquake": "quake",
    "elected": "elect", "elect": "elect", "election": "elect",
    "fired": "fire", "sacked": "fire", "dismissed": "fire",
    "married": "marry", "marry": "marry", "divorced": "divorce",
    "hospitalised": "hospital", "hospitalized": "hospital",
}

#: Single capitalised words that are NOT names (weekdays, months,
#: feed chrome, sentence-start filler). Multi-word sequences are
#: never filtered by this list — "New York" is a name even though
#: "New" alone is not.
_NAME_SINGLETON_STOP = frozenset({
    "monday", "tuesday", "wednesday", "thursday", "friday",
    "saturday", "sunday", "january", "february", "march", "april",
    "may", "june", "july", "august", "september", "october",
    "november", "december", "today", "yesterday", "tomorrow",
    "breaking", "live", "updated", "exclusive", "watch", "video",
    "photos", "opinion", "analysis", "first", "new", "more",
    "what", "how", "why", "here", "there", "this", "that",
    "i", "we",
})

_NAME_SEQ_RE = re.compile(
    r"\b([A-Z][A-Za-z]+(?:'[a-z]+)?"
    r"(?:\s+[A-Z][A-Za-z]+(?:'[a-z]+)?)*)\b")
_CAPS_TOKEN_RE = re.compile(r"\b[A-Z]{3,}\b")


def _ordered_names(title: str | None) -> list[str]:
    """Capitalised names in headline order (see :func:`_event_names`
    for the rules)."""
    if not title:
        return []
    text = str(title).strip()
    names: list[str] = []
    first_word = text.split(None, 1)[0] if text.split() else ""
    first_word_clean = re.sub(r"[^A-Za-z]", "",
                              first_word).lower()
    for match in _NAME_SEQ_RE.finditer(text):
        seq = match.group(1)
        words = [re.sub(r"'s$", "", w) for w in seq.split()]
        words = [w for w in words if w.lower() != "the"]
        if not words:
            continue
        if len(words) == 1:
            word = words[0]
            if word.lower() == first_word_clean:
                continue  # sentence-start capital, not a name
            if word.lower() in _NAME_SINGLETON_STOP:
                continue
            if len(word) < 3:
                continue
        name = " ".join(w.lower() for w in words)
        if name not in names:
            names.append(name)
    for match in _CAPS_TOKEN_RE.finditer(text):
        token = match.group(0).lower()
        if (len(token) >= 3 and token not in _NAME_SINGLETON_STOP
                and token not in names):
            names.append(token)
    return names


def _event_names(title: str | None) -> frozenset[str]:
    """Capitalised names in a headline, lowercased, possessives
    stripped: multi-word sequences ("Warren Buffett", "Kim Jong
    Un", "North Korea") plus standalone all-caps tokens
    ("UNAIDS"). The FIRST word of the title is dropped when it
    stands alone — sentence-start capitalisation ("Chinese state
    media...", "Paying cash...") is not a name — but a multi-word
    sequence starting at word 0 is kept ("Warren Buffett dies...").
    Single capitalised words in the stoplist above are dropped."""
    return frozenset(_ordered_names(title))


def _primary_name(title: str | None) -> str | None:
    """The headline's lead name: the first capitalised name in
    headline order. The event is filed under its lead name —
    "Warren Buffett, US investor who built Berkshire Hathaway,
    dies at 96" is a Warren Buffett story even though it also
    names Berkshire Hathaway, while "Obama and Clinton lead
    tributes after ... Buffett dies" leads with Clinton (Obama
    drops as the sentence-start word), not Buffett — a tribute,
    a different angle."""
    names = _ordered_names(title)
    return names[0] if names else None


def event_core(title: str | None) -> tuple[frozenset[str],
                                            frozenset[str]]:
    """The (names, event-verbs) core of a headline: the part that
    identifies the event. Empty names + empty verbs means the
    headline carries no event signal (a generic headline)."""
    names = _event_names(title)
    verbs = frozenset(
        _EVENT_VERB_CANON[t]
        for t in headline_tokens(title)
        if t in _EVENT_VERB_CANON)
    return names, verbs


def event_fingerprint(title: str | None,
                      published_at=None) -> str:
    """Same-event key: SHA-256 of ``date | names | verbs``.

    ``published_at`` is a datetime (aware or naive) or None; only
    its UTC calendar date enters the key. A headline with no names
    and no event verb falls back to its normalised title, so two
    different generic headlines never share a key while an
    identical title still does."""
    from datetime import timezone as _tz
    date = ""
    if published_at is not None:
        dt = published_at
        if getattr(dt, "tzinfo", None) is not None:
            dt = dt.astimezone(_tz.utc).replace(tzinfo=None)
        date = dt.strftime("%Y-%m-%d")
    names, verbs = event_core(title)
    if names or verbs:
        material = (f"{date}|{'|'.join(sorted(names))}"
                    f"|{'|'.join(sorted(verbs))}")
    else:
        material = f"{date}|title|{normalize_title(title)}"
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


#: Headline openers that mark a question/explainer headline
#: ("What happens to ...?", "How ... changed ..."). Only true
#: interrogatives: auxiliaries are deliberately absent — "Will
#: Smith wins..." leads with a person's name, not a question.
#: A question headline is an analysis of an event's
#: consequences, not a report of the event itself — "What
#: happens to Warren Buffett's $160bn fortune after his
#: death?" is a different cluster from "Warren Buffett dies at
#: 96" even though both name Buffett and the death. The core
#: leg never matches a question headline (the identical-title
#: and similarity legs still can).
_QUESTION_OPENERS = frozenset({
    "what", "how", "why", "who", "whom", "whose", "when",
    "where", "which",
})


def _is_question_headline(title: str | None) -> bool:
    """True when the headline is phrased as a question: it ends
    with "?" or opens with an interrogative word."""
    if not title:
        return False
    text = str(title).strip()
    if text.endswith("?"):
        return True
    first = text.split(None, 1)[0].lower().strip("“\"'(") if text else ""
    return first in _QUESTION_OPENERS


def event_group_key(title: str | None) -> tuple | None:
    """The grouping key for one headline: ``(lead name,
    event verbs)`` — the pair :func:`same_event_core`
    compares — or None when the headline carries no event core
    (no lead name, no event verb, or a question headline).
    Used by the duplicate purge to bucket one event's stories
    without pairwise-comparing every published row."""
    if _is_question_headline(title):
        return None
    primary = _primary_name(title)
    verbs = event_core(title)[1]
    if not primary or not verbs:
        return None
    return (primary, frozenset(verbs))


def same_event_core(title_a: str | None, title_b: str | None) -> bool:
    """The event-core leg of :func:`same_event`: same lead name
    AND same event verb. A name without a verb is a topic, not
    an event, so this never matches on names alone. A question
    headline never matches on the core leg (see
    :data:`_QUESTION_OPENERS`) — it is an explainer about the
    event, not the event report."""
    if _is_question_headline(title_a) or _is_question_headline(title_b):
        return False
    verbs_a = event_core(title_a)[1]
    verbs_b = event_core(title_b)[1]
    primary_a = _primary_name(title_a)
    primary_b = _primary_name(title_b)
    return bool(primary_a and primary_a == primary_b
                and verbs_a and verbs_a == verbs_b)


def same_event(title_a: str | None, title_b: str | None,
               dt_a=None, dt_b=None,
               window_hours: int = 48) -> bool:
    """True when two headlines are the same event: identical
    normalised titles, or EQUAL (names, verbs) cores, or headline
    Jaccard at/above the near-duplicate threshold — in every case
    only when their effective times fall within ``window_hours``
    (when both times are known; an unknown time never blocks the
    match). The dated fingerprint alone would split one event
    across a midnight boundary, so the core comparison here is
    dateless and the window is checked on the datetimes."""
    from datetime import timedelta as _td
    if dt_a is not None and dt_b is not None:
        a = dt_a
        b = dt_b
        if getattr(a, "tzinfo", None) is not None:
            from datetime import timezone as _tz
            a = a.astimezone(_tz.utc).replace(tzinfo=None)
        if getattr(b, "tzinfo", None) is not None:
            from datetime import timezone as _tz
            b = b.astimezone(_tz.utc).replace(tzinfo=None)
        if abs(a - b) > _td(hours=window_hours):
            return False
    if normalize_title(title_a) and (
            normalize_title(title_a) == normalize_title(title_b)):
        return True
    # Same lead name + same event verb: "Warren Buffett dies at
    # 96" and "Warren Buffett, US investor who built Berkshire
    # Hathaway, dies at 96" are one event even though the second
    # names Berkshire Hathaway too. A tribute ("Obama and Clinton
    # lead tributes after ... Buffett dies") files under Obama,
    # and a profile with no event verb never matches on names
    # alone — a name without a verb is a topic, not an event.
    if same_event_core(title_a, title_b):
        return True
    return headline_similarity(title_a, title_b) >= 0.75
