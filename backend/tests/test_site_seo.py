"""Site-SEO tests — Worker 1 (site-seo): the 10/10 fixes for #54
META-160, #64 SCHEMA-CTR, #53 SILO-PATH (schema half), #9
SPEED-PAGE (template half), #56 IMG-ALT (template half), #60
E-E-A-T, #63 CANON-301 (redirect half), #18/#70 llms.txt half,
#37 IMG-MIGRATE, #25 footer sentence (2026-12-03).

All tests are local: no network calls; every database is a tmp
file; image files are Pillow-generated fixtures. End-to-end tests
go through the GENERATED FILES (``out_dir/...``) via
:func:`build_site`. Article titles are never changed by any fix
under test.
"""

import html as html_lib
import json
import re
from pathlib import Path

from backend.app.database import get_engine, get_session
from backend.app.models import Article, ArticleMetadata
from backend.app.sitegen.build import (
    GA4_MEASUREMENT_ID,
    SiteGateError,
    _article_json_ld,
    _description_sentences,
    _hub_json_ld,
    _inject_json_ld,
    _is_stub_description,
    _load_extra_redirects,
    _rehost_story_images,
    _render_article_page,
    _render_homepage,
    _render_llms_txt,
    _render_not_found,
    _render_redirect,
    _render_section_page,
    _render_static_page,
    _seo_description,
    _website_json_ld,
    build_site,
    render_redirects_text,
)
from backend.tests.test_phase30_audit_batch import (
    SITE_URL,
    SETTINGS,
    _make_article,
    _make_image,
    _make_jpeg,
    _make_source,
    _migrated_db,
    _now_naive,
    _publish_committed,
    _read,
    _session,
    _words,
)

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _meta_description(page: str) -> str:
    match = re.search(r'<meta name="description" content="(.*?)">', page)
    assert match, "page has no meta description"
    return html_lib.unescape(match.group(1))


def _ld_json(page: str) -> list[dict]:
    blocks = []
    for match in re.finditer(
            r'<script type="application/ld\+json">\s*(.*?)\s*</script>',
            page, re.DOTALL):
        blocks.append(json.loads(match.group(1)))
    return blocks


def _hero_img_attrs(page: str) -> str:
    match = re.search(
        r'<figure class="story-figure"><img ([^>]+)>', page)
    assert match, "article page has no hero <img>"
    return match.group(1)


def _story_dict(slug, *, section="world", topics=None, body=None):
    return {"id": slug, "section": section, "topics": topics or [],
            "body": body or ["First sentence here. "
                             "Second sentence follows."]}


def _article_dict(slug, *, title="Test story", seo=None):
    return {"slug": slug, "title": title, "seo_description": seo,
            "original_published_at": None, "published_at": None,
            "discovered_at": None, "modified_at": None,
            "image": {"width": 1200, "height": 675}, "tags": []}


# ---------------------------------------------------------------------------
# #54 — META-160: _seo_description
# ---------------------------------------------------------------------------

def test_s54_1_stub_seo_falls_back_to_body():
    article = _article_dict("stub-a", seo="This is a breaking news story.")
    story = _story_dict("stub-a", body=[
        "Israel's Yashar party has reached a coalition deal. "
        "The partners plan to move quickly."])
    assert _is_stub_description("This is a breaking news story.")
    desc = _seo_description(article, story)
    assert "breaking news story" not in desc.lower()
    assert desc.startswith("Israel's Yashar party has reached")
    assert len(desc) <= 160


def test_s54_2_feed_footer_seo_falls_back_to_body():
    seo = ("Picture editors select photographs, updated throughout "
           "the day, from around the world Continue reading...")
    article = _article_dict("photos-a", seo=seo)
    story = _story_dict("photos-a", body=[
        "The Wednesday photos capture weather at both extremes. "
        "In Gaza City, a girl holds a cat close inside her coat."])
    desc = _seo_description(article, story)
    assert "Continue reading" not in desc
    assert "Picture editors select" not in desc
    assert desc.startswith("The Wednesday photos capture weather")


def test_s54_3_usable_stored_seo_is_kept():
    article = _article_dict(
        "normal", seo="A proper description of the story at hand.")
    story = _story_dict("normal")
    assert _seo_description(article, story) == (
        "A proper description of the story at hand.")


def test_s54_4_identical_seo_slides_to_next_sentence():
    # The Kim trio: identical stored descriptions, bodies that
    # differ from the second sentence on.
    seen: dict[str, str] = {}
    shared_seo = ("North Korean leader Kim Jong Un has arrived in "
                  "Beijing for his first state visit to China.")
    first_body = ["Kim Jong Un has arrived in Beijing for a state "
                  "visit. The trip is his first state visit."]
    second_body = ["Kim Jong Un has arrived in Beijing for a state "
                   "visit. Xi and his wife greeted Kim at the station."]
    d1 = _seo_description(
        _article_dict("kim-a", seo=shared_seo),
        _story_dict("kim-a", body=first_body), seen=seen)
    d2 = _seo_description(
        _article_dict("kim-b", seo=shared_seo),
        _story_dict("kim-b", body=second_body), seen=seen)
    assert d1 != d2
    assert len(d1) <= 160 and len(d2) <= 160
    assert "Xi and his wife greeted Kim" in d2


def test_s54_5_identical_bodies_fall_back_to_title_then_slug():
    # Two articles whose stored description and whole body match:
    # the second still gets its own description — from its title
    # when the titles differ, from its slug when even the titles
    # match — and the build never fails over a description.
    seen: dict[str, str] = {}
    shared_seo = "Same text here."
    body = ["Same text here."]
    d1 = _seo_description(
        _article_dict("dup-a", title="First story", seo=shared_seo),
        _story_dict("dup-a", section="", body=body), seen=seen)
    d2 = _seo_description(
        _article_dict("dup-b", title="First story", seo=shared_seo),
        _story_dict("dup-b", section="", body=body), seen=seen)
    assert d1 == "Same text here."
    assert d2 != d1 and d2.startswith("First story.")
    # True duplicate: the title fallback is spent too, so the
    # slug distinguishes.
    d3 = _seo_description(
        _article_dict("dup-c", title="First story", seo=shared_seo),
        _story_dict("dup-c", section="", body=body), seen=seen)
    assert d3 != d1 and d3 != d2 and "dup-c" in d3


def test_s54_6_description_never_over_160():
    long_body = [" ".join(["word"] * 200) + ". Second sentence here."]
    desc = _seo_description(_article_dict("long"),
                            _story_dict("long", body=long_body))
    assert len(desc) <= 160


def test_s54_7_description_sentences_drop_junk():
    sentences = _description_sentences(
        "This is a breaking news story. Real sentence one. "
        "See more Continue reading... Real sentence two.")
    assert sentences == ["Real sentence one.", "Real sentence two."]


# ---------------------------------------------------------------------------
# #64 / #53 — SCHEMA-CTR / SILO-PATH: JSON-LD
# ---------------------------------------------------------------------------

def test_s64_1_article_json_ld_has_logo_and_breadcrumbs():
    article = _article_dict("kim-a")
    story = _story_dict("kim-a", section="world", topics=["iran-us"])
    blocks = _article_json_ld(article, story, SITE_URL, "USNews7",
                              f"{SITE_URL}/images/x.jpg")
    assert "BreadcrumbList" in blocks
    data = json.loads(re.search(
        r'<script type="application/ld\+json">\s*(.*?)\s*</script>',
        blocks, re.DOTALL).group(1))
    assert data["@type"] == "NewsArticle"
    assert data["publisher"]["logo"]["url"] == (
        f"{SITE_URL}/usnews7-logo.png")
    crumbs = [b for b in _ld_json(blocks)
              if b.get("@type") == "BreadcrumbList"]
    assert len(crumbs) == 1
    items = crumbs[0]["itemListElement"]
    assert [c["name"] for c in items] == [
        "Home", "World", "Iran vs America"]
    assert items[2]["item"] == f"{SITE_URL}/topic/iran-vs-america/"


def test_s64_2_article_without_topic_gets_two_crumbs():
    article = _article_dict("plain")
    story = _story_dict("plain", section="tech", topics=[])
    blocks = _article_json_ld(article, story, SITE_URL, "USNews7", None)
    crumbs = [b for b in _ld_json(blocks)
              if b.get("@type") == "BreadcrumbList"]
    assert [c["name"] for c in crumbs[0]["itemListElement"]] == [
        "Home", "Tech"]


def test_s64_3_hub_json_ld_is_collection_page():
    script = _hub_json_ld(kind="section", page_slug="world",
                          label="World", blurb="Borders, journeys.",
                          site_url=SITE_URL, brand="USNews7")
    blocks = _ld_json(script)
    page = [b for b in blocks if b.get("@type") == "CollectionPage"]
    assert len(page) == 1
    assert page[0]["url"] == f"{SITE_URL}/world/"
    assert page[0]["publisher"]["logo"]["url"] == (
        f"{SITE_URL}/usnews7-logo.png")
    crumbs = [b for b in blocks if b.get("@type") == "BreadcrumbList"]
    assert [c["name"] for c in crumbs[0]["itemListElement"]] == [
        "Home", "World"]


def test_s64_4_website_json_ld_has_no_search_action():
    script = _website_json_ld(site_url=SITE_URL, brand="USNews7",
                              description="USNews7 — News from around "
                              "the world, as it happens.")
    blocks = _ld_json(script)
    assert len(blocks) == 1
    assert blocks[0]["@type"] == "WebSite"
    assert "potentialAction" not in blocks[0]
    assert blocks[0]["publisher"]["logo"]["url"] == (
        f"{SITE_URL}/usnews7-logo.png")


def test_s64_5_inject_json_ld_needs_one_head():
    page = "<html><head><title>t</title></head><body></body></html>"
    out = _inject_json_ld(page, "<script>JSON</script>")
    assert out.index("<script>JSON</script>") < out.index("</head>")
    try:
        _inject_json_ld("<html><body>no head</body></html>", "x")
    except SiteGateError:
        pass
    else:
        raise AssertionError("headless page did not raise")


# ---------------------------------------------------------------------------
# #63 — CANON-301: _redirects generation
# ---------------------------------------------------------------------------

def test_s63_1_legacy_rules_are_real_301s():
    text = render_redirects_text(
        category_targets={"technology": "tech", "world": "world",
                          "sports": "sports"},
        topic_targets={"iran-us", "iran-israel", "ukraine-russia"},
        extra_redirects=[])
    assert "/category/technology /tech/ 301" in text
    assert "/category/technology/ /tech/ 301" in text
    assert "/category/world /world/ 301" in text
    assert "/topic/iran-us /topic/iran-vs-america/ 301" in text
    assert "/topic/ukraine-russia /topic/ukraine-vs-russia/ 301" in text
    # iran-israel IS its slug: no redirect needed, none emitted.
    assert "/topic/iran-israel " not in text
    # Nothing redirects to the homepage.
    for line in text.splitlines():
        if line and not line.startswith("#"):
            assert not line.rstrip().endswith(" / 301"), line
    # No meta-refresh anywhere in the mechanism.
    assert "http-equiv" not in text and "refresh" not in text


def test_s63_2_extra_redirects_validated(tmp_path):
    # The repo's redirects file now carries the Kim duplicate 301
    # (audit fix 2026-12-03, item 1: the -2 copy 301s to the plain
    # slug) and the iran-vs-israel near-miss 301s (design audit
    # 2026-12-03, S-03: both spellings 301 to /topic/iran-israel/),
    # plus the 10 duplicate-purge 301s from Phase 8 round 3
    # (2026-12-05: each removed duplicate 301s to its keep URL)
    # and the 5 Nvidia-lawyer merge 301s (2026-12-07).
    # The loader must return exactly those rules, validated.
    rules = _load_extra_redirects(
        PROJECT_ROOT / "data" / "redirects.json")
    assert rules == [{"from": "/article/weeks-after-ghosting-trump-"
                             "north-koreas-kim-gets-the-red-carpet-"
                             "treatment-in-2/",
                     "to": "/article/weeks-after-ghosting-trump-"
                           "north-koreas-kim-gets-the-red-carpet-"
                           "treatment-in/",
                     "status": "301"},
                    {"from": "/topic/iran-vs-israel",
                     "to": "/topic/iran-israel/",
                     "status": "301"},
                    {"from": "/topic/iran-vs-israel/",
                     "to": "/topic/iran-israel/",
                     "status": "301"},
                    {"from": "/article/broncos-defensive-line-coach-"
                             "jamar-cain-dies-at-46-team-says/",
                     "to": "/article/broncos-devastated-by-shock-death-"
                           "of-defensive-line-coach-jamar-cain-at-age-of/",
                     "status": "301"},
                    {"from": "/article/haloti-ngata-super-bowl-champion-"
                             "died-at-42-after-apparent-heart-attack/",
                     "to": "/article/haloti-ngata-super-bowl-champion-"
                           "and-gentle-ravens-legend-dies-at-age-of-42/",
                     "status": "301"},
                    {"from": "/article/michael-caine-oscar-winning-"
                             "british-actor-dies-aged-93/",
                     "to": "/article/michael-caine-icon-of-british-"
                           "cinema-dies-aged-93/",
                     "status": "301"},
                    {"from": "/article/michael-caine-oscar-winning-"
                             "british-legend-dead-at-93/",
                     "to": "/article/michael-caine-icon-of-british-"
                           "cinema-dies-aged-93/",
                     "status": "301"},
                    {"from": "/article/warren-buffett-famed-investor-"
                             "and-philanthropist-dies-aged-96/",
                     "to": "/article/warren-buffett-legendary-investor-"
                           "dies-at-96-2/",
                     "status": "301"},
                    {"from": "/article/warren-buffett-us-investor-who-"
                             "built-berkshire-hathaway-dies-at-96/",
                     "to": "/article/warren-buffett-legendary-investor-"
                           "dies-at-96-2/",
                     "status": "301"},
                    {"from": "/article/warren-buffett-dies-at-96/",
                     "to": "/article/warren-buffett-legendary-investor-"
                           "dies-at-96-2/",
                     "status": "301"},
                    {"from": "/article/german-embassy-in-kyiv-damaged-"
                             "as-eight-killed-in-russian-drone-attacks-"
                             "ukraine/",
                     "to": "/article/risk-of-ukraine-war-spreading-to-"
                           "other-countries-has-grown-in-an-alarming-way/",
                     "status": "301"},
                    {"from": "/article/ex-first-lady-of-paraguay-"
                             "charged-over-alleged-money-laundering-"
                             "scheme/",
                     "to": "/article/paraguay-s-ex-first-lady-arrested-"
                           "in-wake-of-bank-collapse/",
                     "status": "301"},
                    {"from": "/article/trump-names-un-ambassador-mike-"
                             "waltz-as-next-white-house-press-secretary/",
                     "to": "/article/trump-names-mike-waltz-as-next-"
                           "white-house-press-secretary/",
                     "status": "301"},
                    # Nvidia lawyer duplicate merge 2026-12-07:
                    # five retired URLs 301 to the keep report.
                    {"from": "/article/nvidias-top-lawyer-helped-"
                             "shape-us-chip-policy-now-lawmakers-"
                             "want-answers/",
                     "to": "/article/lawmakers-say-top-nvidia-"
                           "lawyer-contradicted-ceo-jensen-huang-"
                           "in-candid/",
                     "status": "301"},
                    {"from": "/article/lawmaker-says-jensen-huang-"
                             "admitted-nvidia-chips-were-diverted-"
                             "to-china-us/",
                     "to": "/article/lawmakers-say-top-nvidia-"
                           "lawyer-contradicted-ceo-jensen-huang-"
                           "in-candid/",
                     "status": "301"},
                    {"from": "/article/nvidia-ceo-back-on-us-"
                             "capitol-hill-as-companys-top-lawyer-"
                             "is-questioned/",
                     "to": "/article/lawmakers-say-top-nvidia-"
                           "lawyer-contradicted-ceo-jensen-huang-"
                           "in-candid/",
                     "status": "301"},
                    {"from": "/article/us-lawmakers-say-nvidias-"
                             "top-lawyer-absolutely-contradicted-"
                             "huang-in-closed/",
                     "to": "/article/lawmakers-say-top-nvidia-"
                           "lawyer-contradicted-ceo-jensen-huang-"
                           "in-candid/",
                     "status": "301"},
                    {"from": "/article/nvidias-top-lawyer-"
                             "contradicted-ceo-huang-in-testimony-"
                             "us-lawmakers-say/",
                     "to": "/article/lawmakers-say-top-nvidia-"
                           "lawyer-contradicted-ceo-jensen-huang-"
                           "in-candid/",
                     "status": "301"}]
    bad = tmp_path / "bad-redirects.json"
    bad.write_text(json.dumps({"redirects": [
        {"from": "/article/x/", "to": "/business/", "status": 410}]}),
        encoding="utf-8")
    try:
        _load_extra_redirects(bad)
    except SiteGateError:
        pass
    else:
        raise AssertionError("status 410 did not raise")


# ---------------------------------------------------------------------------
# #37 — IMG-MIGRATE: rehost helper
# ---------------------------------------------------------------------------

def test_s37_1_raw_host_images_rehosted():
    from backend.app.sitegen.newsroom import RAW_IMAGES_BASE
    newsroom = {"stories": [
        {"id": "a",
         "image": RAW_IMAGES_BASE + "storage/images/aaa.jpg",
         "imageThumb": RAW_IMAGES_BASE + "storage/images/aaa-thumb.jpg"},
        {"id": "b",
         "image": "https://example.com/feed/photo.jpg",
         "imageThumb": None},
        {"id": "c", "image": "/images/ccc.jpg", "imageThumb": None},
    ]}
    copied = {"storage/images/aaa.jpg": "images/aaa.jpg",
              "storage/images/aaa-thumb.jpg": "images/aaa-thumb.jpg"}
    assert _rehost_story_images(newsroom, copied) == 2
    assert newsroom["stories"][0]["image"] == "/images/aaa.jpg"
    assert newsroom["stories"][0]["imageThumb"] == "/images/aaa-thumb.jpg"
    # A publisher's remote feed image is left alone.
    assert newsroom["stories"][1]["image"] == (
        "https://example.com/feed/photo.jpg")
    assert newsroom["stories"][2]["image"] == "/images/ccc.jpg"


# ---------------------------------------------------------------------------
# #60 — E-E-A-T: static pages
# ---------------------------------------------------------------------------

def test_s60_1_about_page_names_no_source():
    page = _render_static_page(
        path="/about/", page_title="About USNews7",
        description="About USNews7.",
        heading="About USNews7", intro="Intro.",
        sections=(("How stories are made", ("Body text.",)),),
        site_url=SITE_URL, brand="USNews7")
    for name in ("BBC", "Guardian", "CNN", "Al Jazeera"):
        assert name not in page
    for link in ("/about/", "/newsroom/", "/contact/",
                 "/corrections/", "/privacy/"):
        assert f'href="{link}"' in page
    blocks = _ld_json(page)
    assert any(b.get("@type") == "WebPage" for b in blocks)
    assert any(b.get("@type") == "BreadcrumbList" for b in blocks)


# ---------------------------------------------------------------------------
# #18/#70 — llms.txt
# ---------------------------------------------------------------------------

def test_s18_1_llms_txt_lists_sections_and_newest():
    articles = [
        {"slug": "story-one", "title": "Story One Happens"},
        {"slug": "story-two", "title": "Story Two Happens"},
    ]
    text = _render_llms_txt(site_url=SITE_URL, brand="USNews7",
                            articles=articles)
    assert text.startswith("# USNews7\n")
    assert "## Sections" in text
    assert f"[World]({SITE_URL}/world/)" in text
    assert "## War & Conflicts" in text
    assert f"[Iran vs America]({SITE_URL}/topic/iran-vs-america/)" in text
    assert "## Newest stories" in text
    assert f"[Story One Happens]({SITE_URL}/article/story-one/)" in text
    for name in ("BBC", "Guardian", "CNN", "Al Jazeera"):
        assert name not in text


# ---------------------------------------------------------------------------
# End to end: the seven known duplicate-description pages
# ---------------------------------------------------------------------------

KIM_SEO = ("North Korean leader Kim Jong Un has arrived in Beijing "
           "for his first state visit to China, weeks after he "
           "snubbed US President Donald Trump's overtures to...")
PHOTOS_SEO = ("Picture editors select photographs, updated "
              "throughout the day, from around the world "
              "Continue reading...")
STUB_SEO = "This is a breaking news story."


def _publish_set_with_seo(tmp_path, specs):
    """Like ``_publish_set`` in test_phase30_audit_batch, but each
    spec may carry ``"seo"``: the stored seo_description forced
    after publishing (the live rows under test: identical
    summaries, stub deks, feed-footer deks)."""
    db_path = _migrated_db(tmp_path)
    images_dir = tmp_path / "images"
    images_dir.mkdir()
    sources: dict[str, object] = {}
    article_ids = []
    slugs = []
    with _session(db_path) as session:
        for i, spec in enumerate(specs):
            category = spec.get("category", "world")
            if category not in sources:
                sources[category] = _make_source(
                    session, f"src-{category}", full_text=True,
                    images=True, category=category)
            source = sources[category]
            hero = _make_jpeg(images_dir / f"hero-{i}.jpg", 1200, 675)
            _make_jpeg(images_dir / f"hero-{i}-thumb.jpg", 400, 225)
            body = (f"Marker {i} alpha: the story reports the latest "
                    f"developments in full. "
                    + (spec.get("body") or "") + " " + _words(250))
            article = _make_article(
                session, source, spec["title"], spec["url"],
                content_mode="A",
                status="published" if spec.get("direct") else "extracted",
                body=body, summary=f"Dek for {spec['title']}.",
                published_at=spec["published_at"])
            _make_image(session, article, f"{spec['url']}/img.jpg",
                        1200, 675, local_path=str(hero))
            if not spec.get("direct"):
                article_ids.append(article.id)
            slugs.append(article.slug)
    for article_id in article_ids:
        assert _publish_committed(db_path, article_id)["status"] == \
            "published"
    engine = get_engine(SETTINGS, db_path=db_path)
    try:
        with get_session(engine) as session:
            for spec, slug in zip(specs, slugs):
                if "seo" not in spec:
                    continue
                article = session.query(Article).filter(
                    Article.slug == slug).one()
                meta = session.query(ArticleMetadata).filter(
                    ArticleMetadata.article_id == article.id).one()
                meta.seo_description = spec["seo"]
            session.commit()
    finally:
        engine.dispose()
    out_dir = tmp_path / "dist"
    stats = build_site(db_path, out_dir, site_url=SITE_URL,
                       brand="USNews7", settings=SETTINGS)
    return stats, out_dir, slugs


def _problem_specs():
    now = _now_naive()
    return [
        {"title": "Kim arrives in Beijing for state visit (A)",
         "url": "https://example.com/kim-a", "published_at": now,
         "seo": KIM_SEO,
         "body": "The trip is his first state visit to the country."},
        {"title": "Kim arrives in Beijing for state visit (B)",
         "url": "https://example.com/kim-b", "published_at": now,
         "seo": KIM_SEO,
         "body": "Xi and his wife greeted Kim at the station."},
        {"title": "Kim arrives in Beijing for state visit (C)",
         "url": "https://example.com/kim-c", "published_at": now,
         "seo": KIM_SEO,
         "body": "Kim reached Beijing after travelling overnight."},
        {"title": "Photos of the day Wednesday",
         "url": "https://example.com/photos-wed", "published_at": now,
         "seo": PHOTOS_SEO,
         "body": "The Wednesday photos capture weather extremes."},
        {"title": "Photos of the day Tuesday",
         "url": "https://example.com/photos-tue", "published_at": now,
         "seo": PHOTOS_SEO,
         "body": "Crab farmers and a foggy Eiffel Tower feature."},
        {"title": "Coalition deal reached in Israel",
         "url": "https://example.com/coalition", "published_at": now,
         "seo": STUB_SEO,
         "body": "Yashar has reached a coalition deal with Bennett."},
        {"title": "UN investigation reports on Lebanon",
         "url": "https://example.com/un-lebanon", "published_at": now,
         "seo": STUB_SEO,
         "body": "A UN investigation says war crimes were committed."},
        {"title": "Ordinary story with a normal description",
         "url": "https://example.com/ordinary", "published_at": now,
         "category": "technology"},
    ]


def test_e2e_0_duplicate_meta_descriptions_on_full_build(tmp_path):
    """#54, 10/10 check: every page has a unique meta description
    ≤160 chars — pinned on a full build of the seven known
    duplicate pages (Kim trio, Photos pair, stub pair)."""
    stats, out_dir, slugs = _publish_set_with_seo(
        tmp_path, _problem_specs())
    assert stats["articles"] == 8
    descriptions = {}
    for slug in slugs:
        page = _read(out_dir, "article", slug, "index.html")
        desc = _meta_description(page)
        assert desc, f"{slug} has an empty meta description"
        assert len(desc) <= 160, f"{slug}: {len(desc)} chars"
        assert "breaking news story" not in desc.lower(), slug
        assert "Continue reading" not in desc, slug
        descriptions.setdefault(desc, []).append(slug)
    dupes = {d: s for d, s in descriptions.items() if len(s) > 1}
    assert not dupes, f"duplicate meta descriptions: {dupes}"


def test_e2e_1_article_page_schema_hero_and_footer(tmp_path):
    """#64 + #9/#56 + #25 on a built article page."""
    _stats, out_dir, slugs = _publish_set_with_seo(
        tmp_path, _problem_specs())
    page = _read(out_dir, "article", slugs[0], "index.html")
    blocks = _ld_json(page)
    assert any(b.get("@type") == "NewsArticle" for b in blocks)
    assert any(b.get("@type") == "BreadcrumbList" for b in blocks)
    news = [b for b in blocks if b.get("@type") == "NewsArticle"][0]
    assert news["publisher"]["logo"]["url"] == (
        f"{SITE_URL}/usnews7-logo.png")
    # The meta description and the JSON-LD description agree.
    assert news["description"] == _meta_description(page)
    attrs = _hero_img_attrs(page)
    assert 'width="1200"' in attrs and 'height="675"' in attrs
    # #25: the footer no longer over-claims photo credits.
    assert ("Photos carry a credit line where one was supplied "
            "with the image." in page)
    assert "where a credit applies" not in page
    # #60: the footer links every trust page.
    for link in ("/about/", "/newsroom/", "/contact/",
                 "/corrections/", "/privacy/"):
        assert f'href="{link}"' in page
    # Titles are untouched by every fix under test.
    assert "<title>Kim arrives in Beijing for state visit (A) | " \
        "USNews7</title>" in page


def test_e2e_2_hubs_homepage_static_llms_redirects(tmp_path):
    """#64 hubs/homepage + #60 static pages + #18/#70 llms.txt +
    #63 _redirects + #37 images, on one built site."""
    stats, out_dir, slugs = _publish_set_with_seo(
        tmp_path, _problem_specs())
    # Hub JSON-LD (CollectionPage + BreadcrumbList).
    world = _read(out_dir, "world", "index.html")
    blocks = _ld_json(world)
    assert any(b.get("@type") == "CollectionPage" for b in blocks)
    assert any(b.get("@type") == "BreadcrumbList" for b in blocks)
    # Homepage WebSite JSON-LD.
    home = _read(out_dir, "index.html")
    blocks = _ld_json(home)
    assert any(b.get("@type") == "WebSite" for b in blocks)
    # Static trust pages exist, are in the sitemap, and carry
    # no third-party source name.
    sitemap = _read(out_dir, "sitemap.xml")
    for slug in ("about", "newsroom", "contact", "corrections",
                 "editorial-policy", "privacy", "author/nadeem"):
        page = _read(out_dir, slug, "index.html")
        assert f"{SITE_URL}/{slug}/" in sitemap
        for name in ("BBC", "Guardian", "CNN", "Al Jazeera"):
            assert name not in page
    assert stats["static_pages"] == 7
    # llms.txt.
    llms = _read(out_dir, "llms.txt")
    assert llms.startswith("# USNews7\n")
    assert "## Sections" in llms and "## War & Conflicts" in llms
    assert "## Newest stories" in llms
    # _redirects: legacy category rules present (driven by the
    # build's source categories); no meta-refresh pages. Topic
    # rules are covered by test_s63_1 with explicit targets —
    # this synthetic build carries no war topics.
    redirects = _read(out_dir, "_redirects")
    assert "/category/technology /tech/ 301" in redirects
    assert "/category/world /world/ 301" in redirects
    assert not (out_dir / "category").exists()
    assert not (out_dir / "topic" / "iran-us").exists()
    # The committed _redirects carries the same legacy rules.
    committed = (PROJECT_ROOT / "frontend" / "public"
                 / "_redirects").read_text(encoding="utf-8")
    assert "/category/technology /tech/ 301" in committed
    assert "/topic/iran-us /topic/iran-vs-america/ 301" in committed
    # #37: no raw-host image URL anywhere on the site; every
    # site-relative image file exists; the logo ships.
    newsroom = json.loads(_read(out_dir, "data", "newsroom.json"))
    assert "raw.githubusercontent.com" not in json.dumps(newsroom)
    for story in newsroom["stories"]:
        for key in ("image", "imageThumb"):
            url = story.get(key)
            if url and url.startswith("/images/"):
                assert (out_dir / url.lstrip("/")).is_file(), url
    assert (out_dir / "usnews7-logo.png").is_file()


# ---------------------------------------------------------------------------
# GA4 — Google tag on every page (2026-12-03)
# ---------------------------------------------------------------------------

def _assert_ga4_tag_once(page: str, where: str) -> None:
    """The gtag.js loader and the config call each appear exactly
    once, inside <head> (before </head>), on every rendered page.
    The measurement id appears twice per page by design — once in
    the loader URL, once in the config call — so the two parts
    are counted separately, never the bare id."""
    assert GA4_MEASUREMENT_ID == "G-L5SN3RPDP7"
    loader = ("https://www.googletagmanager.com/gtag/js"
              f"?id={GA4_MEASUREMENT_ID}")
    config = f"gtag('config', '{GA4_MEASUREMENT_ID}')"
    assert page.count(loader) == 1, f"{where}: loader count"
    assert page.count(config) == 1, f"{where}: config count"
    head = page.split("</head>")[0]
    assert loader in head, f"{where}: loader not in <head>"
    assert config in head, f"{where}: config not in <head>"


def test_ga4_tag_on_every_rendered_page():
    """GA4 (property "US News 7"): the tag is in the <head> of
    the article, section, trust, homepage, 404 and redirect
    pages, exactly once each — and in the SPA shell too, so a
    shell-served route is also measured. Titles are untouched."""
    article = {"slug": "minister-resigns",
               "title": "Minister resigns after damning report",
               "original_published_at": None, "published_at": None,
               "discovered_at": None, "modified_at": None,
               "image": {"width": 1200, "height": 675}, "tags": [],
               "related": []}
    story = {"section": "politics", "topics": [],
             "dek": "The minister resigned after the report.",
             "summary": ["The minister resigned after the report."],
             "body": ["The minister resigned after the report."],
             "image": None, "imageAlt": None, "readMins": 1}
    pages = {
        "article": _render_article_page(
            article, story, site_url=SITE_URL, brand="USNews7"),
        "section": _render_section_page(
            kind="section", page_slug="world", label="World",
            blurb="Test blurb.", stories=[], site_url=SITE_URL,
            brand="USNews7"),
        "static": _render_static_page(
            path="/about/", page_title="About USNews7",
            description="About USNews7.", heading="About USNews7",
            intro="Intro.",
            sections=(("How stories are made", ("Body text.",)),),
            site_url=SITE_URL, brand="USNews7"),
        "homepage": _render_homepage(
            stories=[], site_url=SITE_URL, brand="USNews7"),
        "not-found": _render_not_found(
            site_url=SITE_URL, brand="USNews7"),
        "redirect": _render_redirect(
            target="/world/", title="World news",
            note="This page has moved."),
    }
    for where, page in pages.items():
        _assert_ga4_tag_once(page, where)
    shell = (PROJECT_ROOT / "frontend" / "index.html").read_text(
        encoding="utf-8")
    _assert_ga4_tag_once(shell, "spa-shell")
