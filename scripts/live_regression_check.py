#!/usr/bin/env python3
"""Layer B — live regression check for usnews7.com (QA desk,
2026-12-03; design in the Phase 1 report §3.4). NOT a pytest
test — run by hand or from a scheduled workflow.

Reads the pins in scripts/regression_pins.json, fetches each
pinned URL live, and asserts the pins plus the structural
invariants (one H1, hub panels in pinned order, page-aware
coverage sentences, dek != first body paragraph, FAQ answers
never fragments, no purged slug in the sitemap, HSTS, no broken
internal links in a homepage sample).

The QA-01 lesson is built in: every purged/redirect pin is
fetched 3 times, 10 s apart, and the pin FAILS if ANY probe
disagrees with the expectation — a single probe can pass while
the edge is flapping. Every probe's status, Age, CF-RAY and PoP
are recorded in the report.

Usage (exact command)::

    python3 scripts/live_regression_check.py --base https://usnews7.com --out <dir>

Options: --base (default https://usnews7.com), --out DIR
(default ./live-regression-reports/), --probes N (default 3 for
purged/redirect pins), --timeout S (default 15). Stdlib only.
No environment variables, no secrets, no API keys. The VM egress
proxy is honoured automatically (urllib reads https_proxy from
the environment).

Exit code 0 only when every check passes; 1 otherwise, with the
failing check names in the final line. A Layer B failure does NOT
block a deploy by itself — the runbook is: re-run once after 10
minutes; if it still fails, treat it as a real regression
(QA-01 class) and do not deploy over it. Layer B asserts only
structural facts and pinned facts, never exact story counts,
dates or titles (those change every cycle).
"""

from __future__ import annotations

import argparse
import html as _html
import json
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
PINS_PATH = REPO_ROOT / "scripts" / "regression_pins.json"

USER_AGENT = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/120.0 Safari/537.36")

_FRAGMENT_RES = (
    re.compile(r"\b[A-Z]\.$"),
    re.compile(r"\b(?:Gov|Sen|Rep|Dr|Mr|Mrs|Ms|St|Jr|Sr|Lt|Col|Gen|Sgt|Capt|Prof|Amb|Sec)\.$"),
)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Do not follow redirects: a 301 pin must observe the 301
    itself, not the page it points at."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _fetch(url, timeout):
    """One GET with a desktop UA. Returns (status, headers dict,
    body text). Redirects are NOT followed; 4xx/5xx are returned,
    not raised."""
    opener = urllib.request.build_opener(_NoRedirect)
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with opener.open(req, timeout=timeout) as resp:
            return (resp.status, dict(resp.headers),
                    resp.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as err:
        return (err.code, dict(err.headers),
                err.read().decode("utf-8", "replace"))
    except Exception as err:  # noqa: BLE001 - network errors are data
        return (0, {}, f"FETCH ERROR: {err}")


def _pop(cf_ray):
    """PoP code from a CF-RAY header ('abc123-SJC' -> 'SJC')."""
    if not cf_ray:
        return ""
    return cf_ray.rsplit("-", 1)[-1] if "-" in cf_ray else cf_ray


def _h1s(page):
    return [_html.unescape(re.sub(r"<[^>]+>", "", h)).strip()
            for h in re.findall(r"<h1[^>]*>(.*?)</h1>", page, re.S)]


def _article_links(page):
    return sorted(set(re.findall(r"/article/([^/\"'#]+)/", page)))


def _dek(page):
    match = re.search(r'<p class="story-dek">(.*?)</p>', page, re.S)
    return (_html.unescape(re.sub(r"<[^>]+>", "", match.group(1))).strip()
            if match else None)


def _first_body_p(page):
    match = re.search(
        r'<div class="story-body">.*?<p>(.*?)</p>', page, re.S)
    return (_html.unescape(re.sub(r"<[^>]+>", "", match.group(1))).strip()
            if match else None)


def _faq_pairs(page):
    pairs = []
    for raw in re.findall(
            r'<script type="application/ld\+json">\s*(.*?)\s*</script>',
            page, re.S):
        try:
            block = json.loads(raw.replace("<\\/", "</"))
        except json.JSONDecodeError:
            continue
        if block.get("@type") != "FAQPage":
            continue
        for entity in block.get("mainEntity", []):
            pairs.append((entity["name"],
                          entity["acceptedAnswer"]["text"]))
    return pairs


def _coverage_sentence(page):
    match = re.search(
        r'<section class="hub-data"[^>]*>.*?<p>(.*?)</p>', page, re.S)
    return (_html.unescape(re.sub(r"<[^>]+>", "", match.group(1))).strip()
            if match else None)


def _probe(url, count, timeout, gap=10.0):
    """Fetch a URL `count` times, `gap` seconds apart. Returns a
    list of probe dicts (status, age, cf_ray, pop, bytes,
    location)."""
    probes = []
    for n in range(count):
        if n:
            time.sleep(gap)
        status, headers, body = _fetch(url, timeout)
        probes.append({
            "n": n + 1,
            "status": status,
            "age": headers.get("Age") or headers.get("age"),
            "cf_ray": headers.get("CF-RAY") or headers.get("cf-ray"),
            "pop": _pop(headers.get("CF-RAY")
                        or headers.get("cf-ray")),
            "bytes": len(body.encode("utf-8")),
            "location": headers.get("Location")
                        or headers.get("location"),
        })
        probes[-1]["body"] = body
    return probes


def _check_pin(pin, base, probes_default, timeout):
    """Assert one pin. Returns (passed, evidence, probes)."""
    url = pin.get("base", base).rstrip("/") + pin["url"]
    expect = pin.get("expect", {})
    count = pin.get("probes", 1)
    if count > 1:
        count = probes_default if probes_default else count
    probes = _probe(url, count, timeout)
    evidence = []
    passed = True
    want_status = expect.get("status")
    for probe in probes:
        if want_status is not None and probe["status"] != want_status:
            passed = False
            evidence.append(
                f"probe {probe['n']}: status {probe['status']} "
                f"(want {want_status}, pop {probe['pop'] or '?'}, "
                f"age {probe['age'] or '?'})")
    if "location" in expect:
        for probe in probes:
            if probe["location"] != expect["location"]:
                passed = False
                evidence.append(
                    f"probe {probe['n']}: Location "
                    f"{probe['location']!r} (want "
                    f"{expect['location']!r})")
    body = probes[0]["body"] if probes else ""
    for needle in pin.get("must_contain", []):
        if needle not in body:
            passed = False
            evidence.append(f"body lacks {needle!r}")
    for needle in pin.get("must_not_contain", []):
        if needle in body:
            passed = False
            evidence.append(f"body contains forbidden {needle!r}")
    return passed, evidence, probes


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", default="https://usnews7.com")
    parser.add_argument("--out", default="./live-regression-reports/")
    parser.add_argument("--probes", type=int, default=3,
                        help="probes per purged/redirect pin (default 3)")
    parser.add_argument("--timeout", type=int, default=15)
    args = parser.parse_args(argv)
    base = args.base.rstrip("/")
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    pins = json.loads(PINS_PATH.read_text(encoding="utf-8"))["pins"]

    checks = []

    def record(check_id, passed, evidence, url="", probes=None):
        checks.append({"id": check_id, "url": url, "passed": passed,
                       "evidence": evidence,
                       "probes": probes or []})
        mark = "PASS" if passed else "FAIL"
        print(f"[{mark}] {check_id} {url}"
              + (f" — {'; '.join(evidence)}" if evidence else ""))

    # --- Pinned URLs ---
    for pin in pins:
        passed, evidence, probes = _check_pin(
            pin, base, args.probes, args.timeout)
        record(f"pin:{pin['id']}", passed, evidence,
               pin.get("base", base).rstrip("/") + pin["url"],
               [{k: v for k, v in p.items() if k != "body"}
                for p in probes])

    # --- Structural checks (live) ---
    # Homepage: H1, >=1 article link, HSTS.
    status, headers, home = _fetch(base + "/", args.timeout)
    ok = status == 200 and _h1s(home) == ["Latest news"] \
        and len(_article_links(home)) >= 1
    ev = []
    if status != 200:
        ev.append(f"homepage status {status}")
    if _h1s(home) != ["Latest news"]:
        ev.append(f"homepage H1 is {_h1s(home)}")
    if len(_article_links(home)) < 1:
        ev.append("homepage has no article links in raw HTML")
    hsts = headers.get("Strict-Transport-Security", "")
    if "max-age=63072000" not in hsts or "includeSubDomains" not in hsts:
        ok = False
        ev.append(f"homepage HSTS header is {hsts!r}")
    record("live:homepage", ok, ev, base + "/")

    # Hub pages: one H1, panels present in pinned order, page-2
    # coverage sentence page-aware, page 1 vs page 2 disjoint.
    for relpath in ("/world/", "/ai/", "/topic/iran-vs-america/"):
        _, _, page = _fetch(base + relpath, args.timeout)
        ok, ev = True, []
        if len(_h1s(page)) != 1:
            ok = False
            ev.append(f"{len(_h1s(page))} H1s")
        if 'class="hub-outline"' not in page:
            ok = False
            ev.append("no hub-outline")
        if 'class="hub-data"' not in page:
            ok = False
            ev.append("no hub-data")
        feature = page.find('class="story-feature"')
        outline = page.find('class="hub-outline"')
        data = page.find('class="hub-data"')
        if feature != -1 and (outline < feature or data < feature):
            ok = False
            ev.append("panels precede the lead feature (L-01)")
        record(f"live:hub{relpath}", ok, ev, base + relpath)
    for section in ("ai", "world"):
        _, _, p1 = _fetch(base + f"/{section}/", args.timeout)
        _, _, p2 = _fetch(base + f"/{section}/page/2/", args.timeout)
        ok, ev = True, []
        sent2 = _coverage_sentence(p2)
        if sent2 and "newest" in sent2:
            ok = False
            ev.append(f"page-2 coverage still says 'newest' (L-02): {sent2!r}")
        if set(_article_links(p1)) & set(_article_links(p2)):
            ok = False
            ev.append("page 1 and page 2 share article URLs")
        record(f"live:pagination-{section}", ok, ev,
               base + f"/{section}/page/2/")

    # Sample articles: one H1, dek != first body paragraph, hero
    # img with non-empty alt, FAQ answers never fragments, FAQ
    # counts for the QA-04 articles.
    article_checks = {
        "/article/large-nih-supported-study-identifies-key-underlying-pathways-in-endometriosis/": 3,
        "/article/most-significant-bipartisan-victory-in-decades-congress-sends-landmark/": 5,
        "/article/weeks-after-ghosting-trump-north-koreas-kim-gets-the-red-carpet-treatment-in/": None,
        "/article/ukraine-war-briefing-russia-seizing-displaced-ukrainians-homes-in-mass/": None,
        "/article/federal-judge-pauses-planned-firing-squad-execution-of-fort-hood-shooter/": None,
        "/article/federal-reserve-board-finalizes-rule-that-will-allow-u-s-banks-and-credit/": None,
    }
    for relpath, want_faq in article_checks.items():
        status, _, page = _fetch(base + relpath, args.timeout)
        ok, ev = True, []
        if status != 200:
            ok = False
            ev.append(f"status {status}")
        if len(_h1s(page)) != 1:
            ok = False
            ev.append(f"{len(_h1s(page))} H1s")
        dek, first = _dek(page), _first_body_p(page)
        if dek and first and (first == dek or first.startswith(dek)):
            ok = False
            ev.append("dek repeats as first body paragraph (Fix 4)")
        hero = re.search(
            r'<figure class="story-figure">.*?<img[^>]*alt="([^"]*)"',
            page, re.S)
        if not hero:
            ok = False
            ev.append("no hero img")
        elif not hero.group(1).strip():
            ok = False
            ev.append("hero img has empty alt")
        pairs = _faq_pairs(page)
        for _, answer in pairs:
            if any(rx.search(answer) for rx in _FRAGMENT_RES):
                ok = False
                ev.append(f"fragment FAQ answer: {answer[:60]!r}")
        if want_faq is not None and len(pairs) != want_faq:
            ok = False
            ev.append(f"FAQPage has {len(pairs)} pairs, want {want_faq} (QA-04)")
        record(f"live:article:{relpath.strip('/').split('/')[-1][:40]}",
               ok, ev, base + relpath)

    # Empty war topics (QA-02): the Sudan/Syria pages must list
    # stories — they are empty live although on-topic published
    # articles exist.
    for slug in ("sudan-vs-rsf", "syria-vs-rebels"):
        _, _, page = _fetch(base + f"/topic/{slug}/", args.timeout)
        links = _article_links(page)
        ok = len(links) >= 1
        record(f"live:topic-{slug}-populated", ok,
               [] if ok else ["topic page lists no stories (QA-02)"],
               base + f"/topic/{slug}/")

    # Purged slugs absent from the live sitemap.
    _, _, sitemap = _fetch(base + "/sitemap.xml", args.timeout)
    for slug in (
            "cyber-monday-is-over-but-we-found-the-83-best-deals-that-are-still-live",
            "150-cyber-monday-deals-you-can-still-snag-for-now-vetted-by-the-guardian-us"):
        ok = slug not in sitemap
        record(f"live:sitemap-no-{slug[:30]}", ok,
               [] if ok else ["purged slug still in live sitemap"],
               base + "/sitemap.xml")

    # Internal-link spot sample: up to 20 links off the homepage.
    sample = []
    for slug in _article_links(home)[:12]:
        sample.append(f"/article/{slug}/")
    for relpath in ("/world/", "/ai/", "/about/", "/politics/",
                    "/business/", "/tech/", "/sports/", "/culture/"):
        sample.append(relpath)
    broken = []
    for relpath in sample[:20]:
        status, _, _ = _fetch(base + relpath, args.timeout)
        if status != 200:
            broken.append(f"{relpath} -> {status}")
    record("live:internal-link-sample", not broken,
           broken, base + "/")

    # --- Report ---
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    failed = [c for c in checks if not c["passed"]]
    report = {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "base": base,
        "summary": {"total": len(checks),
                    "passed": len(checks) - len(failed),
                    "failed": len(failed),
                    "failed_ids": [c["id"] for c in failed]},
        "checks": checks,
    }
    json_path = out_dir / f"live-regression-report-{stamp}.json"
    json_path.write_text(json.dumps(report, indent=2) + "\n",
                         encoding="utf-8")
    md_lines = [f"# Live regression check — {base}",
                "",
                f"Generated {report['generated_at_utc']}. "
                f"{report['summary']['passed']}/"
                f"{report['summary']['total']} checks passed.",
                "",
                "| Check | Result | Evidence |",
                "|---|---|---|"]
    for check in checks:
        md_lines.append(
            f"| `{check['id']}` | "
            f"{'PASS' if check['passed'] else 'FAIL'} | "
            f"{'; '.join(check['evidence']) or '—'} |")
    md_path = out_dir / f"live-regression-report-{stamp}.md"
    md_path.write_text("\n".join(md_lines) + "\n", encoding="utf-8")
    print(f"\n{len(checks) - len(failed)}/{len(checks)} checks passed.")
    print(f"Report: {json_path}")
    print(f"Report: {md_path}")
    if failed:
        print("FAILING: " + ", ".join(c["id"] for c in failed))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
