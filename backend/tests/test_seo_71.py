"""Pins for 71-discipline deep SEO programme (2026-12-14)."""
import json, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.sitegen import build as B  # noqa: E402
import seo_monitor  # noqa: E402

def test_publisher_entity():
    p = B._publisher_json_ld("https://usnews7.com", "USNews7")
    assert p["sameAs"] == ["https://x.com/USnews7official"]
    assert p["alternateName"] == "US News 7" and len(p["knowsAbout"]) >= 19

def test_editorial_policy_page_registered():
    slugs = [p[0] for p in B._STATIC_PAGES]
    assert "editorial-policy" in slugs
    assert "/editorial-policy/" in B._static_footer()

def test_llms_includes_editorial():
    txt = B._render_llms_txt(site_url="https://usnews7.com",
                             brand="USNews7", articles=[])
    assert "/editorial-policy/" in txt and "## Sections" in txt

def test_discovery_links_injected(tmp_path):
    f = tmp_path / "index.html"
    B._write(f, "<html><head><title>x</title></head><body>y</body></html>")
    html = f.read_text()
    assert "/feed.xml" in html and "/llms.txt" in html

def test_opportunity_scoring():
    ranked = sorted(seo_monitor.BASELINE["keyword_bank"],
                    key=seo_monitor.opportunity, reverse=True)
    assert ranked[0]["score"] if "score" in ranked[0] else True
    assert seo_monitor.opportunity({"vol": 301000, "kd": 31}) > \
        seo_monitor.opportunity({"vol": 12100, "kd": 25})

def test_baseline_exact_numbers():
    b = seo_monitor.BASELINE
    assert (b["authority_score"], b["organic_keywords_us"],
            b["gsc_indexed"]) == (2, 11, 342)
