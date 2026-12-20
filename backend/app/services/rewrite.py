"""Mode R rewrite: pure text logic (no network, no DB).

A rewrite keeps the source title EXACTLY, restates the facts in
genuinely original words, and reads like a human journalist wrote
it while carrying the search terms readers use (owner quality bar,
2026-11-30): natural keyword placement, varied sentence length,
no formulaic AI phrasing, no keyword stuffing.

Hard rules enforced here and re-checked by the worker before
anything is stored:

* title preserved exactly (the stored title is never rewritten);
* no sentence copied verbatim from the source (any source sentence
  of >= 8 words appearing word-for-word in the rewrite fails);
* no invented quotes — every quoted span in the rewrite must also
  appear in the source text;
* no source mention anywhere: no publisher name, no "originally
  published by", no link-out, no byline;
* facts only: the rewrite is validated against the source text, so
  a provider that invents a statistic or a name fails validation
  on the quote/verbatim checks and on keyword grounding;
* added value (owner order 2026-12-20): what happened in the
  opening, then a "Why it matters" section and a "What happens
  next" section, each substantive (>= 25 words) and built only
  from source facts — significance and next steps explained in
  our own words, never new facts, dates or outcomes.
"""

from __future__ import annotations

import re

from backend.app.services.source_scrub import (
    SOURCE_MENTION_PATTERNS,
    find_dek_leaks as _find_dek_leaks,
    find_source_mentions as _scrub_find_source_mentions,
    split_sentences as _split_sentences,
)

#: The four continuously monitored sources. One dedicated worker
#: queue per source; the names live here so the worker, the
#: publisher and the tests agree on the set.
BIG4_SOURCE_NAMES = (
    "BBC News",
    "BBC World",
    "BBC Technology",
    "CNN Top Stories",
    "The Guardian World",
    "The Guardian US",
    "The Guardian Technology",
    "Al Jazeera",
)

#: Anything that identifies a news publisher. Checked
#: case-insensitively against every rewrite and against the public
#: newsroom JSON. A photo credit naming the photo's own author or
#: licence is not a source mention and is exempt (it never contains
#: these strings). The list lives in ``source_scrub`` (the single
#: source of truth, shared with the scrub and the detector); it is
#: re-exported here so the newsroom gate and the tests keep
#: importing it from this module. Deliberately no bare "guardian"
#: (common noun), "fox", "sky", "ap", "dw", "the independent" or
#: "the conversation" — those are ambiguous and would false-fire;
#: a capital-G "Guardian" is caught by the case-sensitive check
#: in :func:`validate_rewrite` instead.

#: Formulaic AI phrasing the owner explicitly barred. A rewrite
#: containing any of these fails validation.
BANNED_PHRASES = (
    "in conclusion",
    "it is important to note",
    "it is worth noting",
    "delve",
    "moreover",
    "in today's fast-paced world",
    "as an ai",
    "as a language model",
    "in summary",
    "overall,",
)

_STOPWORDS = frozenset("""
a an the and or but of to in on for with at by from as is are was were be
been has have had will would can could should may might this that these
those it its his her their our your my he she they we you i me him us
after before during while when where who whom which what how why not no
yes if then than so such into over under between through against about
above below out up down off once here there all any both each few more
most other some own same too very just also only now then
""".split())

_SENT_RE = re.compile(r"(?<=[.!?])\s+(?=[\"'\(\[]?[A-Z0-9])")
_WORD_RE = re.compile(r"[a-z0-9]+")
_NAME_RE = re.compile(r"\b([A-Z][a-z]{2,}(?: [A-Z][a-z]{2,}){1,2})\b")
_QUOTE_RE = re.compile(r'"([^"]{8,})"')
_TAG_RE = re.compile(r"<[^>]*>")
_WS_RE = re.compile(r"\s+")

# Capitalised sequences that are not person/topic names.
_NAME_STOP = frozenset({
    "The Guardian", "Prime Minister", "Foreign Minister", "White House",
    "Supreme Court", "United States", "United Kingdom", "New York",
    "Los Angeles", "San Francisco", "South China", "North Korea",
    "South Korea", "Saudi Arabia", "World Cup", "Premier League",
    "Champions League", "European Union", "United Nations",
})


def _plain(text: str | None) -> str:
    if not text:
        return ""
    return _WS_RE.sub(" ", _TAG_RE.sub(" ", text)).strip()


def _norm(text: str) -> str:
    """Lowercased, punctuation-free, whitespace-collapsed."""
    return _WS_RE.sub(" ", re.sub(r"[^a-z0-9 ]", " ", text.lower())).strip()


def _sentences(text: str) -> list[str]:
    # Guarded split (Phase 8 round 3): the bare _SENT_RE cut
    # "Earth planning date: Friday, Dec. 4, 2026" after "Dec.".
    # _SENT_RE stays defined for callers that reference it.
    return _split_sentences(_plain(text))


def title_keywords(title: str) -> list[str]:
    """SEO key terms from the kept title: content words (>= 4 chars,
    not stopwords), in title order, deduplicated. These must appear
    naturally in the rewrite's opening paragraph."""
    seen: list[str] = []
    for word in _WORD_RE.findall(title.lower()):
        if len(word) >= 4 and word not in _STOPWORDS and word not in seen:
            seen.append(word)
    return seen


def person_topic_names(title: str, text: str = "") -> list[str]:
    """Candidate famous-person / topic names from the title (and,
    when given, the first 2,000 chars of the source text): sequences
    of 2-3 capitalised words. Used ONLY to search Wikimedia Commons
    for an openly licensed real photo; a candidate is accepted only
    when a Commons file title contains the full name, so a wrong
    guess can never attach an unrelated photo."""
    candidates: list[str] = []
    for haystack in (title, (text or "")[:2000]):
        for match in _NAME_RE.findall(haystack):
            name = match.strip()
            if name in _NAME_STOP or name in candidates:
                continue
            if any(w.lower() in _STOPWORDS for w in name.split()):
                continue
            candidates.append(name)
    return candidates[:4]


# ---------------------------------------------------------------------------
# Size tiers (#36 BULK-AI, 2026-12-03)
# ---------------------------------------------------------------------------
# The bulk pipeline had one shape for every story: 250-400 words,
# 4-6 paragraphs, 2 subheads — whatever the source actually said.
# A 60-word video description stretched to 400 words is padding
# (article 2348 shipped at 191 honest words with a preamble on
# top); an 800-word source squeezed to 400 loses coverage. The
# tier follows the SOURCE word count, and the brief's target
# follows the tier. The 200-word publish floor does not move:
# a short-tier rewrite still needs 200 shipped words, and a
# source too thin for that fails honestly instead of padding
# (see :func:`validate_rewrite`).

#: Source-word-count bands. "short" < 250, "standard" 250-799,
#: "long" >= 800.
SIZE_TIER_SHORT_MAX = 250
SIZE_TIER_LONG_MIN = 800

#: Tier -> brief shape: (target words, paragraphs, subheads).
#: Owner order 2026-12-20: every article adds original value in
#: two required sections — "Why it matters" and "What happens
#: next" — and those two subheads count WITHIN the tier's subhead
#: total (short exactly those two; standard/long may add one/two
#: more in the opening part), so the article still fits its tier.
SIZE_TIER_SPECS = {
    "short": {"words": "200-250", "paragraphs": "3-4",
              "subheads": "2"},
    "standard": {"words": "250-400", "paragraphs": "4-6",
                 "subheads": "2-3"},
    "long": {"words": "400-600", "paragraphs": "6-8",
             "subheads": "3-4"},
}

#: The two required added-value section headings (owner order
#: 2026-12-20), in the order they must appear. Enforced by
#: :func:`validate_rewrite` on new rewrites only.
REQUIRED_SECTION_HEADINGS = ("Why it matters", "What happens next")

#: Minimum shipped words under each required heading — a one-line
#: gesture at significance/next steps is not added value.
REQUIRED_SECTION_MIN_WORDS = 25


def rewrite_size_tier(source_word_count: int) -> str:
    """Size tier for a source text: "short" / "standard" / "long"."""
    if source_word_count < SIZE_TIER_SHORT_MAX:
        return "short"
    if source_word_count >= SIZE_TIER_LONG_MIN:
        return "long"
    return "standard"


def tier_spec(tier: str) -> dict:
    """The brief shape for a tier (unknown tier -> standard)."""
    return dict(SIZE_TIER_SPECS.get(tier)
                or SIZE_TIER_SPECS["standard"])


def build_prompt(title: str, source_text: str, keywords: list[str],
                 tier: str = "standard") -> str:
    """The rewrite brief sent to the text provider. Facts only,
    original wording, human voice, SEO terms carried naturally.
    ``tier`` shapes the brief to the source's size (see
    :func:`rewrite_size_tier`); the 200-word floor is enforced
    by validation, not by the brief."""
    kw = ", ".join(keywords[:8]) if keywords else "the story's subject"
    spec = tier_spec(tier)
    return (
        "Rewrite the news story below in your own words, as a human "
        "journalist would write it for a general news site. Keep the "
        "headline exactly as given; write only the article body.\n\n"
        f"Headline: {title}\n"
        f"Key search terms to use naturally (never stuffed, never "
        f"forced): {kw}. Put the main terms in the first paragraph, "
        "use natural variations of them in subheadings and later "
        "paragraphs.\n\n"
        "Rules (all mandatory):\n"
        f"- {spec['words']} words, {spec['paragraphs']} short "
        f"paragraphs, with {spec['subheads']} short "
        "subheadings (plain text, no markdown, no numbering). "
        "The two required subheadings below count within that "
        "subheading total, and their paragraphs count within the "
        "word and paragraph totals — do not exceed the totals "
        "to fit them in.\n"
        "- Structure the article in exactly this order. First, "
        "the opening paragraph(s): what happened — the news "
        "itself, in your own words. Any additional subheading "
        "beyond the two required ones belongs in this opening "
        "part, before them. Then a subheading on its own line, "
        "exactly 'Why it matters' (those words only, no "
        "punctuation, no numbering), followed by paragraph(s) "
        "of at least 30 words explaining why the story matters: "
        "its significance and context for the people, places or "
        "institutions named, drawn ONLY from facts in the "
        "source below — explain what those facts mean, but add "
        "no new facts, quotes or statistics, and do not "
        "speculate beyond what the source supports. Then a "
        "subheading on its own line, exactly 'What happens "
        "next' (those words only, no punctuation, no "
        "numbering), followed by a paragraph of at least 30 "
        "words on what happens next: the next steps or "
        "timeline ONLY where the source states them. If the "
        "source states no next step, say plainly what remains "
        "undecided or awaited on the source's own facts — for "
        "example a decision, hearing, vote or response the "
        "source names as still to come — without inventing "
        "dates, deadlines or outcomes, and without saying the "
        "source is silent on it.\n"
        "- Use ONLY facts present in the source below. Never invent "
        "quotes, statistics, names, dates or details. If the source "
        "does not state something, do not add it."
        " If the source is too thin to reach the word target, "
        "write what the facts support and stop — never pad with "
        "invented detail.\n"
        "- Never copy a sentence from the source. Restate every fact "
        "in completely different words and sentence structure.\n"
        "- Never name, credit or link to the news organisation the "
        "story came from. Never write 'according to' a publisher.\n"
        "- Never write about the rewriting task itself. Do not "
        "explain what the source does or does not say, do not say "
        "you will keep to the facts, and do not introduce the "
        "rewrite — start with the news.\n"
        "- Write in a natural human voice: vary sentence length and "
        "structure, use plain everyday language and smooth "
        "transitions. Never use these phrases: 'in conclusion', "
        "'it is important to note', 'delve', 'moreover', "
        "'in summary', 'overall,'.\n"
        "- Do not invent a byline, author name or publication date.\n\n"
        "Source story:\n"
        f"{source_text[:6000]}"
    )


def build_retry_prompt(title: str, source_text: str,
                       keywords: list[str], reason: str,
                       tier: str = "standard") -> str:
    """Stricter second attempt after a validation failure."""
    return build_prompt(title, source_text, keywords, tier=tier) + (
        f"\n\nYour previous draft was rejected because: {reason}. "
        "Rewrite again, fixing exactly that problem and nothing else."
    )


def _norm_title_line(line: str) -> str:
    """Title comparison, insensitive to case, quotes/apostrophes
    and trailing punctuation (the LLM echoes the title with
    straight quotes while the stored title uses curly ones)."""
    return "".join(ch for ch in line.lower()
                   if ch.isalnum() or ch.isspace()).strip()


def split_rewrite(text: str, title: str | None = None) -> list:
    """Rewrite text -> body blocks: plain strings (paragraphs) and
    ``{\"type\": \"h\", \"text\": heading}`` subheads. A line that is
    short (<= 8 words), has no sentence-ending punctuation and is
    followed by a paragraph becomes a subhead. A leading line that
    repeats the title is dropped (the title is rendered separately)."""
    lines = [line.strip() for line in (text or "").splitlines()]
    lines = [line for line in lines if line]
    if title and lines and _norm_title_line(lines[0]) == _norm_title_line(title):
        lines = lines[1:]
    blocks: list = []
    for i, line in enumerate(lines):
        words = line.split()
        if (len(words) <= 8 and not line.endswith((".", "!", "?", ":"))
                and i + 1 < len(lines)):
            blocks.append({"type": "h", "text": line})
        else:
            blocks.append(line)
    return blocks


def validate_rewrite(*, title: str, source_text: str,
                     rewrite: str, min_words: int = 200) -> list[str]:
    """Check a rewrite against every hard rule. Returns a list of
    failure reasons (``[]`` = valid). Pure function, unit-tested."""
    problems: list[str] = []
    body = _plain(rewrite)
    # Word count the way the sitegen gate does: words in the SHIPPED
    # body blocks only. split_rewrite drops a title-echo first line
    # and turns short lines into subheads, which the gate does not
    # count — a rewrite of 204 raw words shipped as 184 and froze
    # every collect cycle and deploy for hours (2026-11-30). The
    # validator and the gate must agree, or short rewrites keep
    # slipping through as "done" and blocking the whole site.
    blocks = split_rewrite(rewrite, title)
    shipped = [b for b in blocks if isinstance(b, str)]
    shipped_words = sum(len(_plain(b).split()) for b in shipped)
    if shipped_words < min_words:
        problems.append(
            f"too short ({shipped_words} shipped words, need "
            f"{min_words})")
    # Added-value structure (owner order 2026-12-20), new
    # rewrites only: both required headings must appear as exact
    # heading lines (case-insensitive) via split_rewrite, each
    # with a substantive section under it — the paragraphs after
    # the heading, up to the next subhead. A heading mentioned
    # inside a paragraph, or with extra words/punctuation, is
    # not the required heading and does not count.
    for required in REQUIRED_SECTION_HEADINGS:
        section_words = None
        for i, block in enumerate(blocks):
            if (isinstance(block, dict)
                    and (block.get("text") or "").strip().lower()
                    == required.lower()):
                section_words = 0
                for following in blocks[i + 1:]:
                    if isinstance(following, dict):
                        break
                    section_words += len(_plain(following).split())
                break
        if section_words is None:
            problems.append(
                f"missing required heading: {required!r} "
                "(exact subheading line required)")
        elif section_words < REQUIRED_SECTION_MIN_WORDS:
            problems.append(
                f"section {required!r} too thin "
                f"({section_words} words, need at least "
                f"{REQUIRED_SECTION_MIN_WORDS})")
    lowered = body.lower()
    for phrase in BANNED_PHRASES:
        if phrase in lowered:
            problems.append(f"banned phrase: {phrase!r}")
    # #36 pre-publish gate, validation leg: a rewriter preamble
    # ("The source provides only a brief description...",
    # "I'll keep the rewrite within those stated facts...") is
    # meta-commentary about the rewriting task, not news — it
    # must REJECT the draft, never ship as the dek + body opening
    # (article 2348 shipped exactly that). The scrub in the
    # worker strips it first, so a draft that still carries one
    # after scrubbing is rejected here; the publish gate re-checks
    # the stored text as defence in depth.
    if "rewrite_meta" in _find_dek_leaks(rewrite, title=title):
        problems.append("rewriter preamble in draft "
                        "(meta-commentary about the rewrite, not news)")
    for phrase in ("the source provides",
                   "i'll keep the rewrite", "i will keep the rewrite",
                   "here is a rewrite", "here's a rewrite",
                   "here is the rewrite", "here's the rewrite"):
        if phrase in lowered:
            problems.append(f"rewriter preamble in draft: {phrase!r}")
            break
    # Word-boundary matched (via find_source_mentions): a plain
    # substring check false-fires ("npr" inside "nonprofit" /
    # "unprecedented", "the hill" inside "the hills"). The
    # detector is also case-sensitive for a capital-G "Guardian"
    # (the newspaper); lowercase "guardian" is a common noun
    # ("their parent or guardian would refuse") and must NOT
    # fail a rewrite.
    for pattern in find_source_mentions(body):
        problems.append(f"source mention: {pattern!r}")
    # No verbatim sentence from the source (>= 8 words).
    source_sents = {_norm(s) for s in _sentences(source_text)
                    if len(s.split()) >= 8}
    for sent in _sentences(body):
        if len(sent.split()) >= 8 and _norm(sent) in source_sents:
            problems.append(
                f"verbatim sentence from source: {sent[:80]!r}")
            break
    # No invented quotes: every quoted span must appear in the source.
    source_norm = _norm(source_text)
    for quoted in _QUOTE_RE.findall(body):
        if _norm(quoted) not in source_norm:
            problems.append(f"invented quote: {quoted[:60]!r}")
            break
    # SEO grounding: at least two title key terms in the opening
    # paragraph, and at least three occurrences across the body.
    keywords = title_keywords(title)
    if keywords:
        first_para = _sentences(body)
        opening = _norm(first_para[0]) if first_para else ""
        opening_hits = [k for k in keywords if k in opening]
        if len(opening_hits) < 2 and len(keywords) >= 2:
            problems.append(
                "opening paragraph lacks title key terms "
                f"(found {opening_hits}, need >= 2 of {keywords[:6]})")
        total_hits = sum(body.lower().count(k) for k in keywords)
        if total_hits < 3:
            problems.append(
                f"title key terms too rare in body ({total_hits} hits)")
    return problems


def find_source_mentions(text: str) -> list[str]:
    """Source-mention patterns present in ``text`` (public-JSON gate).
    Word-boundary matched, so "nonprofit" / "unprecedented" are not
    "npr" and "the hills" is not "the hill"; case-sensitive for a
    capital-G "Guardian" (the newspaper) vs lowercase "guardian"
    (common noun)."""
    return _scrub_find_source_mentions(_plain(text))
