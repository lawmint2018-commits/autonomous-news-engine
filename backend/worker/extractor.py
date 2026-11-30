#!/usr/bin/env python3
"""USNews7 extraction worker — extractor module.

Salvaged from the deleted USNews7 worker (Phase 1) and kept for the
new USNews7 build (brand decision D2, 2026-11-29: USNews7 /
usnews7.com — a new build, not a restore). The worker User-Agent is
``USNews7-Extractor/1.0 (usnews7.com)`` (configurable via
``ANE_WORKER_USER_AGENT`` / ``Settings.worker_user_agent`` — see
:mod:`backend.app.services.extraction`), and TLS verification is
runner-aware (see ``CA_BUNDLE`` below).

Rung order (Test 1 verdict GO, 2026-11-29):
  rung 0  trafilatura 2.4.0 — clean article text + page HTML for images.
  rung 0b Mozilla Readability (readability-lxml) on the SAME html — fallback
          when trafilatura returns <200 words. No extra fetch.
  rung 1  Jina Reader (https://r.jina.ai/<url>) — TEXT rung only, neutral
          User-Agent ``curl/8.5.0``, >=20s pacing between calls, 90s backoff
          on 429. Jina's raw word counts include boilerplate and are NEVER
          used for the 200-word gate: Jina markdown is cleaned first
          (header/nav/boilerplate lines dropped) and only the CLEANED text
          is counted and stored.

Image picker (Expert 1 section 4 + Test 1 section 7):
  largest MEASURED variant across JSON-LD image, og:image, twitter:image,
  srcset (incl. data-srcset / lazy attrs) and feed media:content (passed in
  as ``feed_image``). True pixels measured with PIL after download; claimed
  dims are never trusted. Never upscaled. Logos/seals/avatars/SVG rejected.
  HD bar: >= 1,130 px wide.

Lawfulness (hard rule): this module extracts text from any URL it is handed
for MEASUREMENT, but the engine only ever STORES rows its source's
permission mode allows — see
:mod:`backend.app.services.permission_manager`. Publisher/commercial
outlets are never stored as full bodies (Mode B/C). No CAPTCHA is ever
solved; a block is a failure, never a bypass.
"""
import io
import os
import re
import time

import requests
from PIL import Image

WORKER_UA = "USNews7-Extractor/1.0 (usnews7.com)"
JINA_UA = "curl/8.5.0"
BROWSER_UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/120.0 Safari/537.36")

# TLS / CA bundle — runner-aware (Phase 5).
#
# On a GitHub Actions runner there is no egress proxy and no custom CA:
# ``SSL_CA_BUNDLE`` is unset, ``CA_BUNDLE`` stays ``None`` and
# ``_verify()`` returns ``True``, so ``requests`` verifies TLS against
# the system CA bundle exactly as normal. On this VM the egress proxy
# MITMs TLS with a self-signed chain, so the caller (or this import)
# sets ``SSL_CA_BUNDLE`` to the proxy CA path and verification uses
# that bundle. Verification is NEVER disabled: ``_verify()`` returns
# either a CA-bundle path or ``True`` — never ``False``.
CA_BUNDLE = os.environ.get("SSL_CA_BUNDLE") or None

HD_MIN_WIDTH = 1130
PAGE_TIMEOUT = 25
IMAGE_TIMEOUT = 15
JINA_PACING_S = 20
JINA_BACKOFF_S = 90

# Last Jina call timestamp (process-wide pacing).
_last_jina_ts = 0.0


def _verify():
    return CA_BUNDLE or True


def word_count(text):
    return len((text or "").split())


# ---------------------------------------------------------------- fetch
def fetch_html(url, timeout=PAGE_TIMEOUT):
    """GET a page. Returns (status, html, error, final_url)."""
    try:
        r = requests.get(
            url,
            headers={"User-Agent": WORKER_UA,
                     "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"},
            timeout=timeout, verify=_verify(), allow_redirects=True)
        return r.status_code, r.text, None, r.url
    except Exception as e:  # noqa: BLE001 - report, don't crash the run
        return None, None, "%s: %s" % (type(e).__name__, str(e)[:160]), url


# ---------------------------------------------------------------- text rungs
def rung_trafilatura(html, url):
    import trafilatura
    try:
        text = trafilatura.extract(html, url=url, include_images=False,
                                   include_formatting=False)
    except Exception as e:  # noqa: BLE001
        return "", "extract failed: %s: %s" % (type(e).__name__, str(e)[:120])
    return (text or ""), None


def rung_readability(html, url):
    """Mozilla Readability (readability-lxml) on already-fetched HTML."""
    try:
        from readability import Document
        doc = Document(html)
        summary_html = doc.summary()
        text = re.sub(r"<[^>]+>", " ", summary_html or "")
        text = re.sub(r"\s+", " ", text).strip()
        # Decode the common entities Readability leaves behind.
        text = (text.replace("&amp;", "&").replace("&lt;", "<")
                .replace("&gt;", ">").replace("&quot;", '"')
                .replace("&#39;", "'").replace("&apos;", "'")
                .replace("&nbsp;", " "))
        return text, None
    except Exception as e:  # noqa: BLE001
        return "", "readability failed: %s: %s" % (type(e).__name__, str(e)[:120])


BOILERPLATE_LINE = re.compile(
    r"(subscribe|sign up|follow us|share this|read more|related:|also read|"
    r"advertisement|sponsored|copyright|all rights reserved|download (our|the) app|"
    r"back to top|skip to (main )?content|privacy policy|terms of (use|service)|"
    r"cookie policy|newsletter|most read|trending now|get the latest|breaking news alert)",
    re.I)


def clean_jina_markdown(md):
    """Strip Jina's header + boilerplate lines; return cleaned article text.

    Jina returns the whole page as markdown, headers/nav/related-links
    included, so its raw word count is inflated (Test 1 section 6: NASA
    2104w Jina vs 258w real). The 200-word gate is applied ONLY to this
    cleaned text, never to Jina's raw count.
    """
    lines = []
    seen_lines = set()
    for line in (md or "").splitlines():
        s = line.strip()
        if not s:
            continue
        if s.startswith("Title:") or s.startswith("URL Source:"):
            continue
        if s.startswith("Published Time:"):
            continue
        if s.startswith("#") and len(s) < 120:
            continue  # markdown headings / nav labels
        if s.startswith(("*", "-", ">")):
            continue  # markdown list items: nav menus and schedules live here
        if ("sub-navigation" in s or "submenu" in s
                or "Opens in a new window" in s or "©" in s):
            continue  # site chrome / footer
        if s.startswith("![") or (s.startswith("[") and s.endswith(")")):
            continue  # image / bare-link lines
        if len(s) < 40 and BOILERPLATE_LINE.search(s):
            continue
        if BOILERPLATE_LINE.search(s) and len(s) < 120:
            continue
        if len(s.split()) < 4 and not s.endswith((".", "!", "?", "”", '"')):
            continue  # nav labels / date fragments, never article prose
        if s in seen_lines:
            continue  # nav labels repeat verbatim (header + footer)
        seen_lines.add(s)
        lines.append(s)
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", "\n".join(lines))
    text = re.sub(r"[*_`#]", "", text)
    return re.sub(r"\s+", " ", text).strip()


def rung_jina(url):
    """Jina Reader, text only. Returns (cleaned_text, raw_words, error).

    Pacing: >=20s since the previous Jina call; 90s backoff then one retry
    on 429. Neutral UA (a browser UA gets 403 from r.jina.ai — Test 1 §6).
    """
    global _last_jina_ts
    wait = JINA_PACING_S - (time.time() - _last_jina_ts)
    if wait > 0:
        time.sleep(wait)
    jurl = "https://r.jina.ai/" + url
    for attempt in range(2):
        _last_jina_ts = time.time()
        try:
            r = requests.get(jurl,
                             headers={"Accept": "text/markdown",
                                      "User-Agent": JINA_UA},
                             timeout=40, verify=_verify())
        except Exception as e:  # noqa: BLE001
            return "", 0, "Jina fetch failed: %s: %s" % (type(e).__name__, str(e)[:160])
        if r.status_code == 429:
            time.sleep(JINA_BACKOFF_S)
            continue
        if r.status_code != 200:
            return "", 0, "Jina HTTP %s: %s" % (r.status_code, r.text[:200])
        cleaned = clean_jina_markdown(r.text)
        return cleaned, word_count(r.text), None
    return "", 0, "Jina 429 twice"


# ---------------------------------------------------------------- images
SKIP_IMG = re.compile(
    r"pixel|tracking|beacon|1x1|logo|icon|avatar|seal|sprite|placeholder|"
    r"back_top|back-to-top|scroll-top|arrow-up|chevron", re.I)


def image_candidates(html, base_url, feed_image=None):
    """All candidate image URLs, best-first, de-duplicated.

    Order: JSON-LD image, og:image, twitter:image, largest srcset variant
    (incl. data-srcset), plain img src. Feed media:content image is
    appended last as the fallback (SCMP pattern: page has no usable photo,
    the feed does).
    """
    from urllib.parse import urljoin
    cands = []

    def add(kind, u):
        if not u:
            return
        u = u.strip()
        if not u or u.startswith("data:"):
            return
        if u.startswith("//"):
            u = "https:" + u
        try:
            u = urljoin(base_url, u)
        except Exception:  # noqa: BLE001
            return
        if not re.match(r"^https?://", u, re.I):
            return
        if u.lower().endswith(".svg"):
            return
        if (kind, u) not in cands and u not in [c for _, c in cands]:
            cands.append((kind, u))

    for m in re.finditer(r'"image"\s*:\s*\[\s*"((?:https?:)?//[^"]+)"', html):
        add("jsonld-list", m.group(1))
    for m in re.finditer(r'"image"\s*:\s*"?((?:https?:)?//[^",\s\]}]+)', html):
        add("jsonld", m.group(1))
    for pat in (r'<meta[^>]+property=["\']og:image(?::secure_url)?["\'][^>]+content=["\']([^"\']+)["\']',
                r'<meta[^>]+content=["\']([^"\']+)["\'][^>]*property=["\']og:image(?::secure_url)?["\']',
                r'<meta[^>]+(?:name|property)=["\']twitter:image(?::src)?["\'][^>]+content=["\']([^"\']+)["\']',
                r'<meta[^>]+content=["\']([^"\']+)["\'][^>]*name=["\']twitter:image(?::src)?["\']'):
        for m in re.finditer(pat, html):
            kind = "og:image" if "og:image" in pat else "twitter:image"
            add(kind, m.group(1))
    for m in re.finditer(r'<img[^>]+(?:data-srcset|srcset)=["\']([^"\']+)["\']', html):
        best, best_w = None, 0
        for part in m.group(1).split(","):
            bits = part.strip().split()
            if len(bits) == 2 and bits[1].endswith("w"):
                try:
                    w = int(bits[1][:-1])
                    if w > best_w:
                        best_w, best = w, bits[0]
                except ValueError:
                    pass
        if best:
            add("srcset-%dw" % best_w, best)
    for m in re.finditer(r'<img[^>]+src=["\']([^"\']+)["\']', html):
        u = m.group(1)
        if SKIP_IMG.search(u):
            continue
        add("img-src", u)
    if feed_image:
        add("feed-media", feed_image)
    return cands


def measure_image(url, timeout=IMAGE_TIMEOUT):
    """Download an image, return (width, height, error) — true pixels."""
    try:
        r = requests.get(url, headers={"User-Agent": WORKER_UA},
                         timeout=timeout, verify=_verify())
        if r.status_code != 200:
            return None, None, "HTTP %s" % r.status_code
        ctype = (r.headers.get("content-type") or "").lower()
        if "svg" in ctype or url.lower().endswith(".svg"):
            return None, None, "SVG (vector, no pixels)"
        img = Image.open(io.BytesIO(r.content))
        img.verify()
        img = Image.open(io.BytesIO(r.content))
        return img.size[0], img.size[1], None
    except Exception as e:  # noqa: BLE001
        return None, None, "%s: %s" % (type(e).__name__, str(e)[:120])


def pick_best_image(html, base_url, feed_image=None, max_tries=8):
    """Measure candidates until one works; return the LARGEST measured.

    Every measurable candidate is tried (not just the first): the first
    candidate may be a small variant while a later one is the HD original
    (Test 1 C03: og:image 800x450, srcset variant 1200x675).
    Returns dict with url/width/height/kind, or None.
    """
    best = None
    tried = []
    for kind, cand in image_candidates(html, base_url, feed_image)[:max_tries]:
        w, h, err = measure_image(cand)
        if w:
            tried.append({"kind": kind, "url": cand, "width": w, "height": h})
            if best is None or w > best["width"]:
                best = {"url": cand, "width": w, "height": h, "kind": kind}
        else:
            tried.append({"kind": kind, "url": cand, "error": err})
    return best, tried


# ---------------------------------------------------------------- one URL
def extract_url(url, feed_image=None, allow_jina=True, measure_images=True):
    """Full ladder for one URL. Returns a result dict (measurement only).

    ``text`` / ``words`` are the stored-text values: trafilatura first,
    Readability fallback, Jina cleaned text last. ``trafilatura_words`` is
    kept separately so the Test 1 pass bar can be counted exactly the way
    Test 1 counted it.

    ``measure_images``: when False, no image candidate is measured
    (``pick_best_image`` measures up to 8 candidates at 15 s each).
    The rewrite path sets it False — it never uses this image (its own
    image chain runs separately), and the measuring was the dominant
    cost of a rewrite job (first live runs: ~135 s/job, 1 of 14 jobs
    finishing inside the 180 s step budget).
    """
    res = {"url": url, "text": "", "words": 0, "extractor": None,
           "trafilatura_words": 0, "readability_words": 0,
           "jina_raw_words": 0, "jina_cleaned_words": 0,
           "fetch_status": None, "error": None,
           "image": None, "image_tried": [], "html": None}
    status, html, err, final_url = fetch_html(url)
    res["fetch_status"] = status
    res["final_url"] = final_url
    res["html"] = html  # Phase 5: the block detector needs the raw page
    # markup (paywall/CAPTCHA markers live in the HTML, not the text).
    # ``None`` when the fetch itself failed.
    if err or status != 200:
        # Rung 0 could not even load the page (timeout / 403 / broken
        # encoding) — Jina fetches the URL itself, so it is still tried
        # (Test 1 ladder behaviour: WaPo and SCMP resolved this way).
        # With no page HTML the only image source is the feed image.
        res["error"] = "fetch failed: %s" % (err or ("HTTP %s" % status))
        if allow_jina:
            jtext, jraw, jerr = rung_jina(url)
            res["jina_raw_words"] = jraw
            res["jina_cleaned_words"] = word_count(jtext)
            if jerr:
                res["error"] += "; jina: %s" % jerr
            elif res["jina_cleaned_words"] >= 200:
                res["text"], res["words"], res["extractor"] = jtext, res["jina_cleaned_words"], "jina"
        if feed_image and measure_images:
            w, h, ierr = measure_image(feed_image)
            if w:
                res["image"] = {"url": feed_image, "width": w, "height": h, "kind": "feed-media"}
                res["image_tried"] = [{"kind": "feed-media", "url": feed_image, "width": w, "height": h}]
            else:
                res["image_tried"] = [{"kind": "feed-media", "url": feed_image, "error": ierr}]
        return res
    text, terr = rung_trafilatura(html, final_url)
    res["trafilatura_words"] = word_count(text)
    if terr:
        res["error"] = terr
    if res["trafilatura_words"] >= 200:
        res["text"], res["words"], res["extractor"] = text, res["trafilatura_words"], "trafilatura"
    else:
        rtext, _rerr = rung_readability(html, final_url)
        res["readability_words"] = word_count(rtext)
        if res["readability_words"] >= 200:
            res["text"], res["words"], res["extractor"] = rtext, res["readability_words"], "readability"
        else:
            # Keep the longest honest local text as the fallback, whatever
            # the Jina rung does next (a Jina error must not erase it).
            if res["readability_words"] > res["trafilatura_words"]:
                res["text"], res["words"], res["extractor"] = rtext, res["readability_words"], "readability-short"
            else:
                res["text"], res["words"], res["extractor"] = text, res["trafilatura_words"], "trafilatura-short"
            if allow_jina:
                jtext, jraw, jerr = rung_jina(final_url)
                res["jina_raw_words"] = jraw
                res["jina_cleaned_words"] = word_count(jtext)
                if jerr:
                    res.setdefault("error", jerr)
                elif res["jina_cleaned_words"] >= 200:
                    res["text"], res["words"], res["extractor"] = jtext, res["jina_cleaned_words"], "jina"
    if measure_images:
        best, tried = pick_best_image(html, final_url, feed_image)
        res["image"] = best
        res["image_tried"] = tried
    return res
