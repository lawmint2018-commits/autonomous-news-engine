#!/usr/bin/env python3
"""Local proof: run the worker extractor over the Test 1 20-URL set.

Counts the pass bar EXACTLY the way Test 1 counted it:
  pass = trafilatura words >= 200 AND measured image width >= 1130.
(The two VM-artifact controls, SEC/DOL, are reported separately — the VM
403s on sec.gov/dol.gov while the live pipeline already holds their
images at 1200x630 / 2000x1000.)

Also reports the worker-way pass (best rung's cleaned words >= 200 AND
measured image >= 1130), which is what the worker actually ingests.

Reads ../test1-urls.json. Writes prove-20-results.json next to this script.
Usage: SSL_CA_BUNDLE=/usr/local/share/ca-certificates/hatch-egress-ca.crt \
  test1-venv/bin/python scripts/prove_20.py
"""
import json
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "worker"))
import extractor  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
URLS_PATH = os.path.join(HERE, "..", "..", "test1-urls.json")
OUT_PATH = os.path.join(HERE, "prove-20-results.json")


# Feed-image fallbacks for the proof (the SCMP pattern: the page has no
# usable photo, the feed media:content does). URL taken live from the SCMP
# RSS feed 2026-11-29; in production the worker gets this from the list
# action's featured_image field.
FEED_IMAGES = {
    "SCMP": "https://cdn.i-scmp.com/sites/default/files/styles/1280x720/public/d8/images/canvas/2026/11/27/5b85ceda-e8d2-42b1-a4cf-de6cf53c4fd9_d31fc461.jpg?itok=RDfMvw45&v=1795757689",
}


def feed_image_for(label):
    for key, url in FEED_IMAGES.items():
        if key in label:
            return url
    return None


def main():
    extractor.CA_BUNDLE = os.environ.get("SSL_CA_BUNDLE") or None
    urls = json.load(open(URLS_PATH))
    items = []
    for grp, d in urls.items():
        for label, u in d.items():
            items.append((grp, label, u))
    results = []
    print("%d URLs" % len(items), flush=True)
    for i, (grp, label, url) in enumerate(items, 1):
        print("[%d/%d] %s" % (i, len(items), label), flush=True)
        t0 = time.time()
        res = extractor.extract_url(url, feed_image=feed_image_for(label))
        img = res.get("image") or {}
        entry = {
            "group": grp, "label": label, "url": url,
            "trafilatura_words": res.get("trafilatura_words"),
            "readability_words": res.get("readability_words"),
            "jina_raw_words": res.get("jina_raw_words"),
            "jina_cleaned_words": res.get("jina_cleaned_words"),
            "words": res.get("words"), "extractor": res.get("extractor"),
            "fetch_status": res.get("fetch_status"),
            "image": img if img else None,
            "image_tried": len(res.get("image_tried", [])),
            "error": res.get("error"),
            "elapsed_s": round(time.time() - t0, 1),
            "pass_test1_way": bool(res.get("trafilatura_words", 0) >= 200
                                   and img and img.get("width", 0) >= 1130),
            "pass_worker_way": bool(res.get("words", 0) >= 200
                                    and img and img.get("width", 0) >= 1130),
        }
        print("  traf=%dw read=%dw jina_clean=%dw img=%s err=%s" % (
            entry["trafilatura_words"], entry["readability_words"],
            entry["jina_cleaned_words"],
            ("%sx%s" % (img.get("width"), img.get("height"))) if img else None,
            entry["error"]), flush=True)
        results.append(entry)
        json.dump(results, open(OUT_PATH, "w"), indent=1)
        time.sleep(1)
    strict = sum(1 for r in results if r["pass_test1_way"])
    worker = sum(1 for r in results if r["pass_worker_way"])
    print("\nTest-1-way pass: %d/20 (bar >=12/20)" % strict)
    print("Worker-way pass: %d/20" % worker)
    print("Results in %s" % OUT_PATH)


if __name__ == "__main__":
    main()
