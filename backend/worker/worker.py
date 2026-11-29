#!/usr/bin/env python3
"""USNews7 extraction worker — runner.

Modes:
  run       list -> extract up to --max-rows newest-first -> ingest.
  list      print the candidate rows the Catalyst endpoint returns.
  extract   extract ONE url (measurement only, nothing ingested) —
            used by the local 20-URL proof.

Lawfulness (hard rule, enforced here AND server-side in extractionIngest):
  only rows whose source_type is "public-domain" or "cc" are ever
  extracted for ingest. Publisher/commercial rows (BBC, Guardian, NYT,
  Al Jazeera, SCMP, Forbes, Time, Newsweek, NPR, WaPo, ...) stay
  link-outs: they are skipped, never fetched for full bodies, never
  ingested. Unknown source_type is also skipped. No CAPTCHA is solved.

Auth: shared-secret header X-USNews7-Worker-Secret, value from env
EXTRACTION_WORKER_SECRET (GitHub Actions secret — never in a file).
Endpoint base from env INGEST_BASE_URL, e.g.
  https://usnews7-948822962.development.catalystserverless.com/server/extractionIngest
"""
import argparse
import json
import os
import sys
import time
from urllib.parse import urlparse
from urllib import robotparser

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import extractor  # noqa: E402

WORKER_UA = extractor.WORKER_UA
ALLOWED_SOURCE_TYPES = {"public-domain", "cc"}
SECRET_HEADER = "X-USNews7-Worker-Secret"

_robots_cache = {}


def robots_allowed(url):
    """Respect robots.txt for the worker UA; fail-open when unreadable."""
    try:
        host = urlparse(url).netloc
        if host not in _robots_cache:
            rp = robotparser.RobotFileParser()
            rp.set_url("https://%s/robots.txt" % host)
            try:
                rp.read()
            except Exception:  # noqa: BLE001 - unreadable robots.txt: proceed
                _robots_cache[host] = None
                return True
            _robots_cache[host] = rp
        rp = _robots_cache[host]
        return True if rp is None else rp.can_fetch(WORKER_UA, url)
    except Exception:  # noqa: BLE001
        return True


def _headers():
    secret = os.environ.get("EXTRACTION_WORKER_SECRET", "")
    return {SECRET_HEADER: secret, "Content-Type": "application/json",
            "User-Agent": WORKER_UA}


def api_post(base, payload, timeout=30):
    import requests
    r = requests.post(base.rstrip("/") + "/", json=payload,
                      headers=_headers(), timeout=timeout,
                      verify=extractor._verify())
    return r.status_code, r.json() if r.headers.get("content-type", "").startswith("application/json") else {"raw": r.text[:500]}


def cmd_list(base, limit):
    code, data = api_post(base, {"action": "list", "limit": limit})
    print(json.dumps({"http": code, "candidates": len(data.get("candidates", [])),
                      "data": data}, indent=1)[:4000])
    return data


def cmd_run(base, max_rows):
    import requests  # noqa: F401 - keeps requests import local to network use
    started = time.time()
    try:
        code, data = api_post(base, {"action": "list", "limit": max_rows})
    except Exception as e:  # noqa: BLE001
        print(json.dumps({"outcome": "list-failed", "error": str(e)[:200]}))
        return 1
    if code != 200:
        print(json.dumps({"outcome": "list-failed", "http": code, "body": data}))
        return 1
    cands = data.get("candidates", [])
    print("list: %d candidate(s)" % len(cands))
    outcomes = {"ingested": 0, "skipped_lawfulness": 0, "skipped_robots": 0,
                "extract_failed": 0, "gate_failed": 0, "ingest_failed": 0}
    for row in cands:
        stype = (row.get("source_type") or "").strip().lower()
        if stype not in ALLOWED_SOURCE_TYPES:
            outcomes["skipped_lawfulness"] += 1
            print(json.dumps({"slug": row.get("slug"), "outcome": "skip-lawfulness",
                              "source_type": stype, "source_name": row.get("source_name")}))
            continue
        url = row.get("canonical_url") or ""
        if not url or not robots_allowed(url):
            outcomes["skipped_robots"] += 1
            print(json.dumps({"slug": row.get("slug"), "outcome": "skip-robots",
                              "url": url}))
            continue
        res = extractor.extract_url(url, feed_image=row.get("featured_image"))
        img = res.get("image") or {}
        log = {"slug": row.get("slug"), "source_name": row.get("source_name"),
               "extractor": res.get("extractor"), "words": res.get("words"),
               "trafilatura_words": res.get("trafilatura_words"),
               "image": ("%sx%s" % (img.get("width"), img.get("height"))) if img else None,
               "image_kind": img.get("kind"), "fetch_status": res.get("fetch_status"),
               "error": res.get("error")}
        if res.get("error") and not res.get("text"):
            outcomes["extract_failed"] += 1
            print(json.dumps(dict(log, outcome="extract-failed")))
            continue
        if res.get("words", 0) < 200 or not img or img.get("width", 0) < extractor.HD_MIN_WIDTH:
            outcomes["gate_failed"] += 1
            print(json.dumps(dict(
                log, outcome="gate-failed",
                reason=("words<%d" % 200) if res.get("words", 0) < 200 else "image<%dpx" % extractor.HD_MIN_WIDTH)))
            continue
        payload = {"action": "ingest",
                   "row_id": row.get("ROWID"), "slug": row.get("slug"),
                   "article_text": res["text"], "word_count": res["words"],
                   "image_url": img["url"], "image_width": img["width"],
                   "image_height": img["height"],
                   "extractor": res["extractor"], "source_url": res.get("final_url") or url}
        try:
            icode, idata = api_post(base, payload, timeout=30)
        except Exception as e:  # noqa: BLE001
            outcomes["ingest_failed"] += 1
            print(json.dumps(dict(log, outcome="ingest-failed", error=str(e)[:200])))
            continue
        if icode == 200 and idata.get("status") == "success":
            outcomes["ingested"] += 1
            print(json.dumps(dict(log, outcome="ingested")))
        else:
            outcomes["ingest_failed"] += 1
            print(json.dumps(dict(log, outcome="ingest-failed", http=icode, body=str(idata)[:300])))
        time.sleep(1)
    print(json.dumps({"outcome": "run-complete", "seconds": round(time.time() - started, 1),
                      "candidates": len(cands), **outcomes}))
    return 0


def cmd_extract(url, feed_image=None, allow_jina=True):
    res = extractor.extract_url(url, feed_image=feed_image, allow_jina=allow_jina)
    img = res.get("image") or {}
    print(json.dumps({
        "url": url, "extractor": res.get("extractor"), "words": res.get("words"),
        "trafilatura_words": res.get("trafilatura_words"),
        "readability_words": res.get("readability_words"),
        "jina_raw_words": res.get("jina_raw_words"),
        "jina_cleaned_words": res.get("jina_cleaned_words"),
        "fetch_status": res.get("fetch_status"),
        "image": img, "image_tried": len(res.get("image_tried", [])),
        "error": res.get("error"),
        "pass_test1_way": bool(res.get("trafilatura_words", 0) >= 200
                               and img and img.get("width", 0) >= extractor.HD_MIN_WIDTH),
    }, indent=1))
    return 0


def main():
    ap = argparse.ArgumentParser(description="USNews7 extraction worker")
    ap.add_argument("mode", choices=["run", "list", "extract"])
    ap.add_argument("--url", help="URL for extract mode")
    ap.add_argument("--feed-image", default=None, help="feed media:content image fallback")
    ap.add_argument("--max-rows", type=int, default=10)
    ap.add_argument("--no-jina", action="store_true", help="skip the Jina rung")
    args = ap.parse_args()
    extractor.CA_BUNDLE = os.environ.get("SSL_CA_BUNDLE") or None
    base = os.environ.get("INGEST_BASE_URL", "").strip()
    if args.mode == "extract":
        if not args.url:
            ap.error("--url is required for extract mode")
        return cmd_extract(args.url, args.feed_image, allow_jina=not args.no_jina)
    if not base:
        print("INGEST_BASE_URL is not set", file=sys.stderr)
        return 2
    if args.mode == "list":
        cmd_list(base, args.max_rows)
        return 0
    return cmd_run(base, args.max_rows)


if __name__ == "__main__":
    sys.exit(main())
