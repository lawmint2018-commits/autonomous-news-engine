"""Paywall / CAPTCHA block detector (Phase 5).

The CORRECTED rule, proven by the old project (Time / Newsweek / NPR
all extract cleanly once fixed):

    A page counts as blocked ONLY when there is block evidence AND
    the extracted text has fewer than 200 words.

The old project's bug was treating the mere presence of a block
marker (or the word "captcha" anywhere in the HTML) as a block, which
rejected pages that had extracted fine. Two consequences are enforced
here and pinned by tests:

* The bare word ``captcha`` in page HTML — prose, a comment, a footer
  link — is NOT block evidence. Only real CAPTCHA *challenge markup*
  counts (``g-recaptcha``, ``h-captcha``, Cloudflare challenge,
  ``data-sitekey``, ...).
* A page with >= 200 extracted words is NEVER blocked, however many
  markers its HTML carries (a paywall banner on a page whose full
  text was still extracted is not a block).

Block evidence is therefore real markers only:

* paywall / subscribe-wall markup: ``paywall`` / ``subscribe-wall`` /
  ``regwall`` in a ``class``/``id``/``data-*`` attribute, or wall
  phrases ("subscribe to continue reading", "this article is for
  subscribers", "you have reached your free article limit", ...).
  The bare word "paywall" in article prose is not markup and does
  not count.
* CAPTCHA challenge markup: ``g-recaptcha``, ``h-captcha``,
  ``cf-challenge`` / ``cf-turnstile``, ``data-sitekey``,
  ``challenges.cloudflare.com``, ``__cf_chl_`` — the challenge
  widgets/scripts themselves, never the bare word.
* HTTP 401 / 403 on the article URL: the fetch did not deliver the
  article. (The words gate still applies: a 403 with >= 200 words
  of extracted text is not blocked.)
* Block-page phrases: "access denied", "verify you are human",
  "are you a robot", "you have been blocked", "unusual traffic".

``detect_block`` never fetches anything and never raises on odd
input; it only inspects what it is handed. An empty body with no
evidence is NOT blocked — it is a ``too_short`` / ``no_body``
extraction failure, a different outcome (see
:mod:`backend.app.services.article_extractor`).
"""

from __future__ import annotations

import re

from backend.worker.extractor import word_count

#: The word gate: a page with at least this many extracted words is
#: never blocked, whatever its HTML contains.
MIN_WORDS_NOT_BLOCKED = 200

# Each entry: (evidence label, compiled pattern). Patterns are matched
# against the raw HTML. They deliberately require markup or a wall
# phrase — never a bare keyword in prose.
_MARKERS: tuple[tuple[str, re.Pattern[str]], ...] = (
    # -- Paywall / subscribe-wall markup --------------------------------
    ("paywall_markup",
     re.compile(r'''(?:class|id|data-[a-z-]+)\s*=\s*["'][^"']*'''
                r'''(paywall|subscribe-wall|subscription-wall|regwall|'''
                r'''metered-paywall|soft-paywall)[^"']*["']''', re.I)),
    ("paywall_phrase",
     re.compile(r'''(subscribe\s+to\s+continue\s+reading'''
                r'''|to\s+continue\s+reading[,.]?\s+please\s+subscribe'''
                r'''|this\s+article\s+is\s+for\s+subscribers'''
                r'''|subscription\s+required\s+to\s+(read|continue|access)'''
                r'''|sign\s+in\s+to\s+read\s+(the\s+)?full\s+(article|story)'''
                r'''|register\s+to\s+(read|continue\s+reading)'''
                r'''|you\s+have\s+reached\s+your\s+free\s+article\s+limit'''
                r'''|free\s+article\s+limit'''
                r'''|become\s+a\s+subscriber\s+to\s+read'''
                r'''|subscribe\s+to\s+read\s+(the\s+)?full)''', re.I)),
    # -- CAPTCHA challenge markup (never the bare word "captcha") -------
    ("captcha_challenge",
     re.compile(r'''(g-recaptcha|h-captcha|hcaptcha|cf-challenge'''
                r'''|cf-turnstile|data-sitekey|challenges\.cloudflare\.com'''
                r'''|__cf_chl_|captcha-challenge|recaptcha/api\.js'''
                r'''|hcaptcha\.com/1/api\.js)''', re.I)),
    # -- Block-page phrases ----------------------------------------------
    ("block_page_phrase",
     re.compile(r'''(access\s+denied|you\s+have\s+been\s+blocked'''
                r'''|verify\s+you\s+are\s+human|are\s+you\s+a\s+robot'''
                r'''|unusual\s+traffic\s+from\s+your\s+computer\s+network'''
                r'''|request\s+blocked|forbidden\s+access'''
                r'''|please\s+verify\s+you\s+are\s+not\s+a\s+robot)''', re.I)),
)


def find_block_evidence(html: str | None, fetch_status: int | None) -> list[str]:
    """Return the block-evidence labels found in the HTML / status.

    The bare word "captcha" (or "paywall") in prose produces no
    evidence. HTTP 401/403 is evidence on its own — the fetch did not
    deliver the article — but the caller still applies the word gate.
    """
    evidence: list[str] = []
    html = html or ""
    for label, pattern in _MARKERS:
        if pattern.search(html):
            evidence.append(label)
    if fetch_status in (401, 403):
        evidence.append(f"http_{fetch_status}")
    return evidence


def detect_block(html: str | None, extracted_text: str | None,
                 fetch_status: int | None,
                 min_words: int = MIN_WORDS_NOT_BLOCKED) -> dict:
    """Decide whether a fetched page is blocked.

    Returns ``{"blocked": bool, "evidence": [str], "words": int}``.

    Blocked ONLY when evidence exists AND ``words < min_words``
    (default 200). An empty body with no evidence is not blocked;
    a 400-word extraction on a page that merely mentions "captcha"
    is not blocked; a paywall page with 114 words is.
    """
    words = word_count(extracted_text)
    evidence = find_block_evidence(html, fetch_status)
    blocked = bool(evidence) and words < min_words
    return {"blocked": blocked, "evidence": evidence, "words": words}
