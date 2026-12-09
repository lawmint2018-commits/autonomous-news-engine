#!/usr/bin/env python3
"""Submit every URL in the live sitemaps to IndexNow (Bing et al.).

The key file must already be live at https://usnews7.com/<key>.txt.
IndexNow accepts up to 10,000 URLs per POST; submissions are shared
with participating search engines. Google does not participate.
"""
import json
import sys
import urllib.request
import xml.etree.ElementTree as ET

HOST = "usnews7.com"
KEY = "c0211f351f655c9be7b4013f8f1b5b71"
SITEMAPS = [
    "https://usnews7.com/sitemap.xml",
    "https://usnews7.com/news-sitemap.xml",
]
ENDPOINT = "https://api.indexnow.org/indexnow"


def sitemap_urls(url):
    req = urllib.request.Request(url, headers={"User-Agent": "USNews7-IndexNow/1.0"})
    with urllib.request.urlopen(req, timeout=60) as resp:
        root = ET.fromstring(resp.read())
    ns = {"sm": "http://www.sitemaps.org/schemas/sitemap/0.9"}
    return [el.text.strip() for el in root.findall(".//sm:loc", ns) if el.text]


def main():
    urls = []
    seen = set()
    for sitemap in SITEMAPS:
        for url in sitemap_urls(sitemap):
            if url not in seen and url.startswith(f"https://{HOST}/"):
                seen.add(url)
                urls.append(url)
    print(f"unique sitemap URLs: {len(urls)}")
    for i in range(0, len(urls), 10000):
        batch = urls[i:i + 10000]
        payload = json.dumps({
            "host": HOST,
            "key": KEY,
            "keyLocation": f"https://{HOST}/{KEY}.txt",
            "urlList": batch,
        }).encode()
        req = urllib.request.Request(
            ENDPOINT,
            data=payload,
            headers={"Content-Type": "application/json; charset=utf-8"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=120) as resp:
                print(f"batch {i // 10000 + 1}: {len(batch)} URLs -> HTTP {resp.status}")
        except urllib.error.HTTPError as e:
            print(f"batch {i // 10000 + 1}: {len(batch)} URLs -> HTTP {e.code} {e.read()[:300]!r}")
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
