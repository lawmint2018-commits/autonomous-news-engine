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
