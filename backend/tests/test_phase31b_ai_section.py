"""Phase 31b tests — the AI section.

Owner order 2026-12-02 (same deploy as Phase 31): add "AI" as a
new top-level menu item and a real section — a static page at
``/ai`` (like the Phase 30 section pages: self-canonical, lists
its stories, in ``sitemap.xml``) plus a homepage block, so fresh
AI news from the existing sources files there as it arrives.

Design (the classifier treats AI as a beat, not a bucket):

* ``ai`` is a section (menu order after Tech) with its own STRONG
  keywords — the AI terms moved out of ``tech`` (artificial
  intelligence, machine learning, ChatGPT, OpenAI, DeepSeek,
  Anthropic, ai) plus LLM, large language model, neural network,
  generative AI, deep learning, chatbot(s), GPT, foundation model.
  "gemini" is deliberately NOT an AI term: the constellation
  (NASA skywatching) would false-positive.
* ``_ai_override``: a distinctive AI term anywhere, or the bare
  word "AI" in the headline, files the story under AI even when
  its feed bucket says Technology. A bare "ai" in the body alone
  does not override — too many tech stories merely mention AI in
  passing. "ai" sits before "tech" in SECTION_PRIORITY so an AI
  story that also names a tech company files under AI.
* ``ai`` is in HOMEPAGE_NEWS_SECTIONS, so AI stories keep the
  ``major`` flag and show on the homepage (in the new AI block);
  without it they would vanish from the homepage entirely.

The backfill needs no stored update: the section is computed
fresh at every build (``build_newsroom`` calls
``classify(article)``), so the next build files the existing AI
articles into ``ai`` automatically — the /ai page is populated
at launch. Verified against the real newsroom in the deploy
check (see the Phase 31 report), not only in fixtures.

All tests are local: no network calls; every database is a tmp
file. Tests go through the GENERATED FILES (``out_dir/...``) via
:func:`build_site`.
"""

import re
import xml.etree.ElementTree as ET
from datetime import timedelta
from pathlib import Path

from backend.app.services import major as major_mod
from backend.app.services.classifier import SECTIONS as CLASSIFIER_SECTIONS
from backend.app.services.classifier import classify
from backend.app.sitegen.build import SECTION_INFO
from backend.tests.test_phase30_audit_batch import (
    FRONTEND_DIR,
    NS,
    SITE_URL,
    _now_naive,
    _publish_set,
    _read,
)


# ---------------------------------------------------------------------------
# T31b.1 — AI content files under AI, including past the Tech bucket.
# ---------------------------------------------------------------------------

def test_t31b_1_ai_classifier():
    # Distinctive AI terms: AI section, from any source.
    assert classify({"title": "OpenAI unveils new reasoning model",
                     "body_text": ""})["section"] == "ai"
    assert classify({"title": "ChatGPT now writes code for developers",
                     "body_text": ""})["section"] == "ai"
    assert classify({"title": "New LLM beats humans at maths",
                     "body_text": ""})["section"] == "ai"
    assert classify({"title": "GPT-5 is here, says OpenAI",
                     "body_text": ""})["section"] == "ai"
    # Bare "AI" in the headline: the story is about AI.
    assert classify({"title": "AI experts to be embedded around England",
                     "body_text": ""})["section"] == "ai"
    assert classify({"title": "Burnham warns AI reaching a tipping point",
                     "body_text": ""})["section"] == "ai"
    # The override beats a Technology feed bucket: an AI story from
    # a tech feed files under AI, not Tech.
    assert classify({"title": "Anthropic finds flaw in encryption",
                     "body_text": "", "category": "technology"}
                    )["section"] == "ai"
    assert classify({"title": "OpenAI frontier model cracks cyber-test",
                     "body_text": "", "category": "technology",
                     "feed_categories": ["Technology"]}
                    )["section"] == "ai"
    # A bare "ai" in the body alone does NOT override a Technology
    # bucket (the story merely mentions AI in passing).
    assert classify({"title": "Tech Life",
                     "body_text": "This week: AI datacentres and "
                                  "their power use.",
                     "category": "technology"})["section"] == "tech"
    # ... but from a world feed the same mention still files under
    # AI through the normal content signals (as it filed under Tech
    # before, via the same hit).
    assert classify({"title": "Delia Smith joins campaign against "
                              "Norfolk datacentre",
                     "body_text": "The campaign is about AI "
                                  "datacentres and their power use.",
                     "category": "world"})["section"] == "ai"
    # "gemini" is the constellation, not the model: no AI filing.
    assert classify({"title": "What's Up: December Skywatching Tips "
                              "from NASA",
                     "body_text": "Look for Gemini in the winter sky."}
                    )["section"] == "science"
    # Non-AI regressions: the AI terms moved out of tech, so plain
    # tech still files as tech and nothing else moved.
    assert classify({"title": "Nvidia unveils new graphics chip",
                     "body_text": ""})["section"] == "tech"
    assert classify({"title": "NASA researchers find a new species "
                              "in the deep ocean",
                     "body_text": ""})["section"] == "science"
    assert classify({"title": "California wildfires force thousands "
                              "to leave their homes",
                     "body_text": ""})["section"] == "us"
    # An AI story that also names a tech company files under AI
    # (ai sits before tech in SECTION_PRIORITY).
    assert classify({"title": "Google launches new AI feature",
                     "body_text": ""})["section"] == "ai"


# ---------------------------------------------------------------------------
# T31b.2 — AI stories stay major (homepage-visible).
# ---------------------------------------------------------------------------

def test_t31b_2_ai_is_a_homepage_news_section():
    assert "ai" in major_mod.HOMEPAGE_NEWS_SECTIONS
    assert major_mod.is_major("OpenAI unveils new model", "ai")
    assert not major_mod.is_major("OpenAI unveils new model", "opinion")


# ---------------------------------------------------------------------------
# T31b.3 — /ai/ is a real static page, populated at launch.
# ---------------------------------------------------------------------------

def test_t31b_3_ai_section_page_and_sitemap(tmp_path):
    fresh_at = _now_naive() - timedelta(hours=1)
    specs = [
        {"title": "OpenAI unveils new reasoning model",
         "url": "https://example.com/world/openai-model",
         "published_at": fresh_at, "category": "world",
         "body": "OpenAI said the new model reasons better. The "
                 "ChatGPT maker called it a step forward."},
        {"title": "Anthropic says AI models can now write code",
         "url": "https://example.com/tech/anthropic-code",
         "published_at": fresh_at - timedelta(minutes=5),
         "category": "technology",
         "body": "Anthropic said its models can write production "
                 "code. The AI lab published the results."},
        {"title": "Nvidia unveils new graphics chip",
         "url": "https://example.com/tech/nvidia-chip",
         "published_at": fresh_at - timedelta(minutes=10),
         "category": "technology",
         "body": "Nvidia said the chip is twice as fast for gaming."},
    ]
    stats, out_dir, slugs = _publish_set(tmp_path, specs)
    assert stats["section_pages"] == 19  # 11 sections + 8 topics

    # /ai/ — real page, both AI stories listed, self-canonical.
    # The technology-feed Anthropic story is there too: the AI
    # override filed it under AI at build time (the backfill).
    page = _read(out_dir, "ai", "index.html")
    assert "<title>AI News Today — Models, Makers and What Comes Next | USNews7</title>" in page
    assert ('<link rel="canonical" '
            f'href="{SITE_URL}/ai/">') in page
    assert f'href="{SITE_URL}/article/{slugs[0]}/"' in page
    assert f'href="{SITE_URL}/article/{slugs[1]}/"' in page
    assert "OpenAI unveils new reasoning model" in page
    assert "Anthropic says AI models can now write code" in page
    # Phase 8 (story counts, Dec 5, owner order): no count.
    assert "2 stories" not in page
    assert "Nvidia unveils new graphics chip" not in page
    assert 'http-equiv="refresh"' not in page
    # The section nav links to AI (and the other sections).
    assert '<a href="/ai/">AI</a>' in page
    assert '<a href="/tech/">Tech</a>' in page

    # /tech/ — only the plain tech story; the AI stories moved out.
    tech = _read(out_dir, "tech", "index.html")
    assert f'href="{SITE_URL}/article/{slugs[2]}/"' in tech
    assert "Nvidia unveils new graphics chip" in tech
    assert "OpenAI unveils new reasoning model" not in tech
    # Phase 8 (story counts, Dec 5, owner order): no count.
    assert "1 story" not in tech

    # The sitemap carries /ai/ (non-empty) with a full-datetime
    # lastmod, like the other section pages.
    root = ET.fromstring(_read(out_dir, "sitemap.xml"))
    by_loc = {}
    for entry in root.iter(f"{{{NS}}}url"):
        loc = entry.find(f"{{{NS}}}loc").text
        lastmod = entry.find(f"{{{NS}}}lastmod")
        by_loc[loc] = lastmod.text if lastmod is not None else None
    assert f"{SITE_URL}/ai/" in by_loc
    assert by_loc[f"{SITE_URL}/ai/"] is not None
    assert "T" in by_loc[f"{SITE_URL}/ai/"]
    assert by_loc[f"{SITE_URL}/ai/"].endswith("Z")
    assert f"{SITE_URL}/tech/" in by_loc


# ---------------------------------------------------------------------------
# T31b.4 — the section lists agree (menu, builder, classifier).
# ---------------------------------------------------------------------------

def test_t31b_4_ai_in_every_section_list():
    # Phase 4: the frontend data file is TypeScript now
    # (sections.js -> sections.ts in the Phase 1/2 redesign);
    # the invariant is unchanged.
    text = (FRONTEND_DIR / "src" / "data" / "sections.ts").read_text(
        encoding="utf-8")
    sections_part = text.split("export const TOPICS")[0]
    ids = re.findall(r"\{\s*id:\s*'([^']+)'", sections_part)
    assert ids == list(SECTION_INFO)
    assert ids == list(CLASSIFIER_SECTIONS)
    assert ids.index("ai") == ids.index("tech") + 1
    # The homepage has an AI block, after Tech.
    assert "{ id: 'ai', name: 'AI', kind: 'section' }" in text
    blocks = re.findall(r"\{\s*id:\s*'([^']+)',\s*name:\s*'[^']+',\s*kind:",
                        text)
    assert blocks.index("ai") == blocks.index("tech") + 1
