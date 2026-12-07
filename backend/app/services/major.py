"""The major-news rule for the USNews7 homepage (2026-11-30).

Owner order: the homepage carries MAJOR news only — Politics, US, War
and the other news sections — and no minor/commerce/deals items in any
homepage slot (Top story, Today's 7, Latest rail, section blocks).

This module is the single home of that rule so the sitegen (which
writes the ``major`` flag into newsroom.json), the rewrite worker
(which spends scarce rewrite calls on major stories first) and the
tests all agree on what "major" means.

A story is major when its section is a news section AND it is not
commerce. War stories are major news too — they live in the world /
us / politics sections and carry a war topic, so the War block is the
same rule plus a war-topic match.

Commerce detection is deliberately conservative: it needs a real
shopping signal, not the word "deals" or "sale" on its own. Known
non-commerce titles that must stay major:

* "Fact Sheet: President Donald J. Trump Secures Historic Economic
  Deals for American Workers" — deals = agreements.
* "Black Friday spending climbs nearly 6%, signalling strong
  holiday shopping season" — economic news about the shopping season.
* "Man injured by 'explosive device' near Northern Ireland shopping
  centre" — shopping = a place.
* "ICE agent drags man out of shop in Minneapolis" — shop = a store.
* "Discount retailer Poundstretcher up for sale, boss tells
  staff" — a business story about a retailer being sold, not a
  shopping story: "discount" is the retailer's type and "up for
  sale" is a company being sold, not products discounted.

Known commerce titles it must catch:

* "These Cyber Monday deals on kitchen appliances are a recipe
  for success" (deals + a product word).
* "Save 50% on electric toothbrushes ... with these Cyber Monday
  sales" (save + %).
* "50 gifts you can still shop for less" (gifts + shop).
* "51 stocking stuffers to shop" (stocking stuffer).
* "I'm an outdoors editor. Here's what to buy at REI's Cyber Monday
  sale" (what to buy + Cyber Monday).
* Any CNN Underscored or Guardian Filter URL (shopping verticals).

Known miss, accepted: "Temps may be dropping, but these
weatherproofing deals are still hot" — deals with no other shopping
signal. It is caught by the URL rule when it comes from a shopping
vertical, and it is one title among hundreds.
"""

from __future__ import annotations

import re

__all__ = [
    "HOMEPAGE_NEWS_SECTIONS",
    "WAR_TOPICS",
    "is_commerce",
    "is_outlet_branded",
    "is_major",
    "is_war",
]

#: Sections whose stories may appear in a homepage slot. Opinion and
#: culture are not homepage slots (opinion has its own band; culture
#: is a section page only).
HOMEPAGE_NEWS_SECTIONS = (
    "world",
    "us",
    "politics",
    "business",
    "tech",
    "ai",
    "science",
    "health",
    "sports",
)

#: War topics (see backend/app/services/classifier.py). A story is a
#: war story when any of its topics is one of these.
WAR_TOPICS = ("iran-us", "iran-israel", "ukraine-russia",
              "israel-gaza", "sudan-rsf", "myanmar-rebels",
              "yemen-houthis", "syria-rebels")

# --- commerce detection ---------------------------------------------------

#: Business-sale idiom, not shopping: a company / retailer being
#: sold ("Discount retailer Poundstretcher up for sale") is business
#: news, even though it contains "discount" (the retailer's type)
#: and "sale". Checked before any title signal, after the
#: shopping-URL rule (a shopping-vertical URL stays commerce
#: whatever the title says).
_NOT_COMMERCE_RE = re.compile(
    r"discount (?:retailer|chain|store|supermarket|grocer)"
    r"|\bup for sale\b",
    re.I,
)

#: URL fragments that only a shopping vertical carries.
_SHOPPING_URL_MARKERS = ("underscored", "thefilter", "/deals/", "/shopping/")

#: The two sales events. Alone they are NOT commerce (a story about
#: Black Friday spending is economic news); they only count when a
#: shopping signal is also present.
_EVENT_RE = re.compile(r"cyber monday|black friday", re.I)

#: "deals" on its own is not commerce either ("Historic Economic
#: Deals" are agreements). It counts with a shopping signal.
_DEALS_RE = re.compile(r"\bdeals\b", re.I)

#: Signals that make a title commerce on their own. Deliberately
#: narrow: "to buy" is left out ("How to buy a home" is not
#: shopping), as is "worth buying" ("a stock worth buying" is
#: finance).
_SINGLE_SIGNAL_RE = re.compile(
    r"coupons?|discounts?|gift guides?|stocking stuffers?"
    r"|what to buy|worth the splurge"
    r"|save \d+\s*%|save up to|up to \d+\s*% off|\d+\s*%\s*off"
    r"|deals of the day|deals under \$"
    r"|best (?:cyber monday|black friday) (?:deals|sales)"
    r"|products worth",
    re.I,
)

#: Product words that only count together with "deals" or a sales
#: event — so "Black Friday spending climbs ... holiday shopping
#: season" stays major, while "Cyber Monday deals on kitchen
#: appliances" is commerce. Generic shop/shopping/buy words are NOT
#: in this list (they would false-fire on the spending story).
_PAIRED_SIGNAL_RE = re.compile(
    r"\bsale\b|\bsales\b"
    r"|kitchen appliances|air ?fryers?|air purifiers?"
    r"|electric toothbrushes?|headphones?|laptops?|\btvs?\b"
    r"|mattress(?:es)?|jewelry|furniture|devices|earbuds|vacuums?"
    r"|toys|shoes|clothing|coffee makers?|skincare"
    r"|best (?:\w+ )?(?:deals|sales|gifts)",
    re.I,
)

#: Buying words. One of these alone is not commerce ("shopping
#: centre", "dragged out of shop"); TWO DIFFERENT kinds are
#: ("50 gifts you can still shop" — gifts + shop).
_BUY_WORD_RE = re.compile(r"\bshop\b|\bshopping\b|\bgifts?\b", re.I)


def _text(title: str) -> str:
    return (title or "").strip()


def is_commerce(title: str, url: str | None = None) -> bool:
    """True when the title (and URL, when given) is a shopping / deals
    / gift-guide piece rather than news."""
    text = _text(title)
    if not text:
        return False

    # A shopping-vertical URL is commerce whatever the title says.
    if url:
        lowered = url.lower()
        if any(marker in lowered for marker in _SHOPPING_URL_MARKERS):
            return True

    # A business being sold is news, not shopping — "discount" is
    # the retailer's type and "up for sale" is the company, not a
    # price cut. Guarded before the title signals so a business
    # story is never rejected as commerce at ingest.
    if _NOT_COMMERCE_RE.search(text):
        return False

    # One strong shopping signal is enough on its own.
    if _SINGLE_SIGNAL_RE.search(text):
        return True

    # "deals" or a sales event needs a second shopping signal so that
    # economic news ("Black Friday spending climbs", "Historic
    # Economic Deals") stays major.
    if _DEALS_RE.search(text) or _EVENT_RE.search(text):
        if _PAIRED_SIGNAL_RE.search(text):
            return True

    # Two different buying words ("gifts" + "shop") are commerce;
    # one word repeated ("shop owner ... in a shop") is not.
    kinds = {m.lower().rstrip("s") for m in _BUY_WORD_RE.findall(text)}
    if len(kinds) >= 2:
        return True

    return False


def is_war(topics) -> bool:
    """True when any of the story's topics is a war topic."""
    return bool(set(topics or ()) & set(WAR_TOPICS))


def is_major(title: str, section: str, topics=(), url: str | None = None) -> bool:
    """True when the story belongs in a homepage slot: a news section
    and not commerce."""
    if (section or "").lower() not in HOMEPAGE_NEWS_SECTIONS:
        return False
    return not is_commerce(title, url=url)


# --- outlet-branded pieces -------------------------------------------------
# Owner order 2026-12-07: other outlets' branded editorials, recipe
# columns and reader callouts must not publish on USNews7. This is a
# format/brand test, not a topic test: legitimate news that merely
# mentions an outlet, a recipe metaphor, or a public callout by
# officials stays publishable.

_BRANDED_TITLE_RES = (
    # Outlet editorials / house views.
    re.compile(r"^the guardian view on\b", re.I),
    re.compile(
        r"^(?:the )?(?:guardian|bbc|cnn|reuters|associated press|"
        r"new york times|washington post|financial times|"
        r"wall street journal|bloomberg|politico|axios|npr|"
        r"sky news|fox news|al jazeera|euronews|france 24|"
        r"the independent|the conversation) view on\b", re.I),
    re.compile(r"\|\s*editorial\s*$", re.I),
    # Recipe columns. The metaphor guard below keeps phrases such
    # as "a recipe for disaster" in legitimate news.
    re.compile(r"\brecipes?\b", re.I),
    # Reader callouts / community prompts.
    re.compile(
        r"^(?:share your|tell us|send us|we want to hear)\b", re.I),
    re.compile(r"\btell us (?:how|what|your)\b", re.I),
    re.compile(r"\breader call ?outs?\b", re.I),
    # Outlet podcast pages and named branded series.
    re.compile(r"(?:[|–—-]\s*)podcast\s*$", re.I),
    re.compile(
        r"\|\s*(?:a kitchen in rome|the sweet spot|the close up|"
        r"first dog on the moon)\s*$", re.I),
    # Reader-branded features and outlet self-promotion.
    re.compile(r"\bguardian readers\b", re.I),
    re.compile(
        r"\b(?:watch|stream)\b.*\bguardian(?:'s|’s)?\b.*"
        r"\bdocumentary\b|\bguardian(?:'s|’s)?\b.*"
        r"\bdocumentary\b.*\b(?:watch|stream|free)\b|"
        r"\bdocumentary\b.*\bstream on the guardian\b", re.I),
)
_RECIPE_METAPHOR_RE = re.compile(
    r"\brecipe for (?:success|disaster|chaos|failure|trouble|"
    r"conflict|war|crisis|collapse|instability)\b", re.I)
_BRANDED_AUTHOR_RE = re.compile(
    r"^(?:editorial|guardian community team)$", re.I)


def is_outlet_branded(title: str, author: str | None = None,
                      url: str | None = None,
                      categories=None) -> bool:
    """True for another outlet's branded editorial/column/callout.

    ``categories`` is accepted for call-site compatibility; category
    alone (Food, Culture, Life and style) never condemns a story.
    """
    text = _text(title)
    if author and _BRANDED_AUTHOR_RE.match(author.strip()):
        return True
    if not text:
        return False
    if _RECIPE_METAPHOR_RE.search(text) and not re.search(
            r"\brecipes\b|['’]s recipe\b", text, re.I):
        # Do not let the generic recipe pattern catch the metaphor;
        # other branded patterns below can still apply.
        text = _RECIPE_METAPHOR_RE.sub("", text)
    return any(pattern.search(text) for pattern in _BRANDED_TITLE_RES)
