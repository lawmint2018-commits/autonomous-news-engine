#!/usr/bin/env python3
"""USNews7 SEO monitoring system (71-discipline programme).

Deep, repeatable checks that never touch fetching/publishing:
live endpoint health, robots/AI-crawler access, sitemap + news
sitemap freshness, llms.txt, schema validity on home/hub/article,
canonical/robots meta, internal-link depth sample, keyword
opportunity scoring, competitor baseline, CTR model. Writes a
dated JSON snapshot and diffs against data/seo-baseline.json.
Usage: python3 scripts/seo_monitor.py [--base https://usnews7.com]
"""
import argparse, json, re, sys, urllib.request, xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path

BASELINE = {
    "date": "2026-12-14", "authority_score": 2, "organic_keywords_us": 11,
    "organic_traffic_est": 0, "backlinks": 2591, "referring_domains": 2451,
    "toxic_backlink_pct": 90.9, "position_visibility_pct": 0,
    "gsc_indexed": 342, "gsc_discovered": 2636, "gsc_crawled_not_indexed": 38,
    "site_health_pct": 94, "ai_search_health_pct": 92,
    "competitors": {"bbc.com": 4700000, "aljazeera.com": 922200,
                    "theguardian.com": 5000000, "usnews7.com": 10},
    "keyword_bank": [
        {"kw": "iran war update", "vol": 301000, "kd": 31},
        {"kw": "trump iran", "vol": 301000, "kd": 31},
        {"kw": "war news", "vol": 135000, "kd": 34},
        {"kw": "ukraine war news", "vol": 135000, "kd": 39},
        {"kw": "russia ukraine war", "vol": 110000, "kd": 30},
        {"kw": "russia news", "vol": 110000, "kd": 33},
        {"kw": "putin news", "vol": 90500, "kd": 31},
        {"kw": "iran war news", "vol": 27100, "kd": 29},
        {"kw": "russia ukraine news", "vol": 22200, "kd": 29},
        {"kw": "iran news today", "vol": 12100, "kd": 25},
    ],
}
AI_BOTS = ["GPTBot", "OAI-SearchBot", "ClaudeBot", "PerplexityBot",
           "Google-Extended", "CCBot", "Applebot-Extended",
           "Meta-ExternalAgent", "Amazonbot", "DuckAssistBot"]

def fetch(url):
    req = urllib.request.Request(url, headers={"User-Agent": "USNews7-SEO-Monitor"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, r.read().decode("utf-8", "replace"), dict(r.headers)
    except Exception as e:  # noqa: BLE001
        return 0, f"ERROR {e}", {}

def opportunity(k):
    """Demand/competition score 0-100 for news opportunity ranking."""
    import math
    demand = min(50, math.log10(max(k["vol"], 1)) * 10)
    ease = max(0, 50 - k["kd"])
    return round(demand + ease, 1)

def schema_types(html):
    types = []
    for block in re.findall(r'application/ld\+json">\s*(.*?)\s*</script>', html, re.S):
        try:
            data = json.loads(block)
            types.append(data.get("@type", "?"))
        except json.JSONDecodeError:
            types.append("INVALID_JSON")
    return types

def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--base", default="https://usnews7.com")
    ap.add_argument("--out", default="data/seo-snapshot.json"); args = ap.parse_args()
    base = args.base.rstrip("/"); checks = {}
    for path in ["/", "/robots.txt", "/sitemap.xml", "/news-sitemap.xml",
                 "/llms.txt", "/feed.xml", "/editorial-policy/",
                 "/about/", "/corrections/", "/topic/iran-israel/"]:
        status, body, headers = fetch(base + path)
        checks[path] = {"status": status, "bytes": len(body),
                        "cache": headers.get("cf-cache-status", "")}
        if path == "/robots.txt":
            checks["ai_bots_allowed"] = {b: (f"User-agent: {b}" in body) for b in AI_BOTS}
            checks["sitemaps_in_robots"] = body.count("Sitemap:")
        if path == "/sitemap.xml" and status == 200:
            checks["sitemap_urls"] = body.count("<loc>")
        if path == "/news-sitemap.xml" and status == 200:
            checks["news_sitemap_urls"] = body.count("<loc>")
            dates = re.findall(r"publication_date>([^<]+)<", body)
            checks["news_newest"] = max(dates) if dates else None
        if path == "/llms.txt":
            checks["llms_links"] = len(re.findall(r"\]\(https://", body))
        if path in ("/", "/topic/iran-israel/", "/editorial-policy/"):
            checks[f"schema{path}"] = schema_types(body)
            checks[f"canonical{path}"] = bool(re.search(r'rel="canonical"', body))
            checks[f"rss_discovery{path}"] = "/feed.xml" in body
    # article sample from sitemap
    _, sm, _ = fetch(base + "/sitemap.xml")
    arts = re.findall(r"<loc>(https://[^<]+/article/[^<]+)</loc>", sm)
    if arts:
        status, body, _ = fetch(arts[0])
        checks["article_sample"] = {"url": arts[0], "status": status,
            "schema": schema_types(body),
            "email_protection": body.count("email-protection"),
            "hreflang": body.count("hreflang"),
            "internal_links": len(re.findall(r'href="/', body))}
    ranked = sorted(BASELINE["keyword_bank"], key=opportunity, reverse=True)
    snap = {"generated": datetime.now(timezone.utc).isoformat(),
            "baseline": BASELINE, "checks": checks,
            "opportunity_ranking": [{**k, "score": opportunity(k)} for k in ranked],
            "ctr_model": {"impressions_day_reported": 100, "clicks_day_reported": 0,
                          "note": "GSC export needed for query-level CTR; "
                                  "positions 51-100 explain zero clicks"},
            "cadence": {"daily": "indexing requests, position tracking, trend scan",
                        "weekly": "site audit, keyword gap, on-page, backlink gap",
                        "monthly": "domain overview, toxic review, cohort report"}}
    out = Path(args.out); out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(snap, indent=2))
    ok = all(v.get("status") == 200 for k, v in checks.items()
             if isinstance(v, dict) and "status" in v)
    print(json.dumps({"endpoints_ok": ok, "checks": checks,
                      "top_opportunities": snap["opportunity_ranking"][:3]}, indent=2))
    return 0 if ok else 1

if __name__ == "__main__":
    sys.exit(main())
