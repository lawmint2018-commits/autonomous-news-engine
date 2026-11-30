# USNews7 source licences — verbatim republication record (Phase 17, 2026-11-30)

Verbatim full-text republication is lawful ONLY for the sources in
§1. Every other source in the registry is deactivated and contributes
nothing (see §2). Commercial publishers (BBC, Guardian, NYT, Reuters,
AP, NPR, CBS, etc.) never permit verbatim republication; their
articles stay out of the published set entirely.

Attribution rule: every Mode A article carries the attribution its
licence requires (author + outlet + link to the original). CC -ND
licences require the text verbatim, no edits (only time/place/style
touches are allowed).

## 1. Verbatim-allowed sources (Mode A)

### 1a. US federal government — public domain (17 USC 105)

Works of the US federal government are public domain. Licence
evidence: 17 USC 105
(https://www.law.cornell.edu/uscode/text/17/105). Attribution is
good practice, not a legal requirement. Images: federal works
include agency-produced photos, so `permission_images` is True for
these sources (third-party wire photos embedded in a release remain
a per-item risk the extractor does not check).

| Source | Feed URL | Notes |
|---|---|---|
| White House | https://www.whitehouse.gov/news/feed/ | |
| NASA Breaking News | https://www.nasa.gov/rss/dyn/breaking_news.rss | |
| NASA Image of the Day | https://www.nasa.gov/rss/dyn/lg_image_of_the_day.rss | |
| US State Department | https://www.state.gov/feed/ | inactive: feed dead, no RSS offered |
| CDC Newsroom | https://tools.cdc.gov/api/v2/resources/media/316422.rss | |
| NIH News Releases | https://www.nih.gov/news-releases/feed.xml | |
| NOAA News | https://www.noaa.gov/rss.xml | |
| USGS News | https://www.usgs.gov/news/all/feed | |
| SEC Press Releases | https://www.sec.gov/news/pressreleases.rss | |
| US Department of Labor | https://www.dol.gov/rss/releases.xml | |
| US Treasury | https://home.treasury.gov/news/press-releases/rss | inactive: feed 404s |
| HHS News | https://www.hhs.gov/rss/news.xml | inactive: runner 403s |
| USDA News | https://www.usda.gov/rss/latest-releases.xml | inactive: runner 403s |
| CISA News | https://www.cisa.gov/rss.xml | |
| HUD Press Releases | https://www.hud.gov/rss/press_releases | inactive: feed 404s |
| EPA News Releases | https://www.epa.gov/newsreleases/rss.xml | inactive: feed 404s |
| US Department of Energy | https://www.energy.gov/rss/news | |
| FTC News | https://www.ftc.gov/feeds/press-release.xml | |
| FBI News | https://www.fbi.gov/news/press-releases/RSS | |
| US Department of Justice (new) | https://www.justice.gov/news/rss | ~30 releases/day (PPN World monitor, Nov 2026); probe 2026-10-22: HTTP 200, 25 items, newest 5.8h old (rugbrain rss-feed-health) |
| US Department of War (new) | https://www.war.gov/DesktopModules/ArticleCS/RSS.ashx?ContentType=1&Site=945&max=10 | Dept of Defense renamed Dept of War, 2026; ~2 posts/day (Zetfeed, Nov 2026); search engine fetched the feed XML with items |
| US Dept of Veterans Affairs (new) | https://news.va.gov/feed/ | probe 2026-05-05: 30 entries, 7 fresh in 72h. Pipeline risk (not licence): VA.gov pages failed re-fetch on oversized pages in Nov 2026 |
| US Commodity Futures Trading Commission (new) | https://www.cftc.gov/PressRoom/PressReleases/rss.xml | in rugbrain verified feed list, 2026-10-25 |
| US Federal Reserve (new) | https://www.federalreserve.gov/feeds/press_all.xml | probe 2026-10-22: HTTP 200, 20 items (rugbrain rss-feed-health) |

### 1b. Voice of America — public domain, with a wire-content caveat

- Licence: text produced exclusively by VOA is public domain
  (VOA Terms of Use / Copyright Statement:
  "All text, audio and video material produced exclusively by the
  Voice of America is in the public domain. Credit for any use of
  VOA material should be given to voanews.com, Voice of America,
  or VOA.").
- Evidence: https://www.voanews.com/ terms (mirrored at
  https://d2c72hkaqrcfxm.cloudfront.net/p/5338.html) and 17 USC 105.
- Feed: https://www.voanews.com/api/ — live per Inoreader
  (21 posts/week, 48h success rate 100%, 89 posts in 30 days, Nov 2026).
- **Caveat — wire content:** VOA also carries AP / AFP / Reuters
  text, photos and graphics under licence; that material "is not in
  the public domain and may not be copied, redistributed, sold, or
  published". The pipeline has no per-item licence check, so VOA is
  a gate candidate ONLY once a wire-credit filter exists (exclude
  items credited to AP/AFP/Reuters). Images: `permission_images`
  False — VOA states some images/graphics are licensed, not PD.
- **Caveat — domestic use:** VOA/insidevoa usage guidance says US
  domestic media need a per-piece Usage Request for blanket use.
  That is a distribution policy, not a copyright rule; the text is
  still PD as a federal work. Flagged here so the owner can weigh it.

### 1c. Creative Commons outlets — text only, images NOT covered

| Source | Licence | Evidence | Attribution required |
|---|---|---|---|
| The Conversation | CC BY-ND 4.0 | https://theconversation.com/uk/republishing-guidelines — "We publish under a Creative Commons — Attribution/No derivatives licence"; "images, charts and graphics are NOT covered under our Creative Commons licence" | authors + institutions, The Conversation, backlink, page-view counter |
| ProPublica | CC BY-NC-ND 3.0 | https://www.propublica.org/ republishing guidelines ("Republish This Story for Free", CC BY-NC-ND 3.0); also https://creativecommons.org/2009/05/22/propublica-wants-you-to-steal-their-stories/ | "Author Name, ProPublica"; "This story was originally published by ProPublica" + link; PixelPing tag; canonical URL = ProPublica URL |
| Global Voices | CC BY 3.0 | https://community.globalvoices.org/2021/06/weve-updated-gvs-republishing-guidelines-heres-what-you-need-to-know/ — "All Global Voices' work is currently published under a https://creativecommons.org/licenses/by/3.0/ license" | notice at the TOP of the article stating it was originally published by GV + link back |
| Wikinews | CC BY 2.5 (to 16 Dec 2024) / CC BY 4.0 (after) | https://en.wikinews.org/wiki/Wikinews:Copyright — "All material published on Wikinews after December 16, 2024 is licensed under … CC BY 4.0 … prior … CC BY 2.5" | credit Wikinews |
| Texas Tribune (new) | CC BY-NC-ND 4.0 | Tribune article footer: "Republish our articles for free, online or in print, under a Creative Commons license"; republishers credit "Texas Tribune (CC BY-NC-ND 4.0)" (e.g. https://www.thejackpot.blog/node/Texassuedforfailingtoprocessmorethan500000voterregistrations, https://thecrudelife.substack.com/p/texas-has-thousands-of-abandoned). Feed: https://www.texastribune.org/feeds/main/ — live per Inoreader (55 posts/week, 48h success 100%) and Zetfeed (~5 posts/day) | author + Tribune, canonical URL + pixel tracker per Tribune guidelines |
| European Commission Press Corner (new) | CC BY 4.0 | Commission Decision 2011/833/EU on the reuse of Commission documents (OJ L 330, 14.12.2011, p. 39) — https://eur-lex.europa.eu/legal-content/GA/TXT/?uri=CELEX:32011D0833 — "Unless otherwise noted, the reuse of this document is authorised under a Creative Commons Attribution 4.0 International (CC-BY 4.0) licence". Feed: https://ec.europa.eu/commission/presscorner/api/rss?language=en — "Official Commission press-release RSS (valid on 9 Nov 2026)" (ORBIT2036 source registry); imported daily from it by officially.news (Oct–Nov 2026) | appropriate credit, changes indicated. Photos/material not owned by the EU NOT covered — `permission_images` False |

Image rule for all §1c sources: `permission_images` is False.
Each outlet's own guidelines state images/charts/graphics are
licensed separately (often commercial agency photos) and are not
covered by the CC licence on the text.

### 1d. EU institutions — reuse with attribution

| Source | Basis | Evidence |
|---|---|---|
| European Parliament News | recorded as `public_domain` in the registry (pre-existing claim, not re-verified this pass) | Parliament reuse policy: press material freely reusable with attribution. Photos not covered — see §3. |

## 2. Deactivated — commercial publishers (contribute nothing)

23 of the 31 non-full-text registry sources are `is_active=False`
and carry no `content_mode` config, so `mode_for()` falls through
to "B", which the publish gate refuses for excerpt-less items.
They are: Reuters World, AP Top News, NPR News, NPR World, CBS
News, NBC News, ABC News, Fox News, Sky News, DW Top Stories, DW
World, France 24, Euronews, Politico, USA Today, ABC Australia,
The Hindu, The Independent, ScienceDaily, Phys.org, MIT News, UN
News, WHO News. Six were already inactive for dead feeds (Reuters,
AP, CNN, Politico, USA Today, UN News); the other 25 were
deactivated by Phase 17 on 2026-11-30. No article records were
deleted.

The other 8 are ACTIVE as Mode B (headline + feed excerpt +
link-out, never verbatim) for real-time sync since 2026-11-30:
BBC News, BBC World, BBC Technology, The Guardian World, The
Guardian US, The Guardian Technology, Al Jazeera, and CNN Top
Stories. CNN has no live public RSS (edition.rss frozen Aug 2024,
other endpoints Apr 2023), so it is fed by its robots.txt-listed
Google News sitemap (https://www.cnn.com/sitemap/news.xml —
headline + URL + publication date + image, no excerpt); the excerpt
comes from each article page's `<meta name="description">` only
(head metadata, never the body). Google News RSS
(news.google.com/rss/search?q=site:cnn.com) was REJECTED as a CNN
route: its own terms limit it to rendering Google News results in
a personal feed reader for personal, non-commercial use and
expressly prohibit any other use — populating a public site with
it would breach those terms.

## 3. Open licence caveats the owner/coordinator still has to decide

1. **Anti-bulk terms vs automated ingestion.** The Conversation
   ("You can't systematically republish all of our articles") and
   ProPublica ("You can't republish our material wholesale, or
   automatically; you need to select stories to be republished
   individually", and "You can't use our work to populate a website
   designed to improve rankings on search engines or solely to gain
   revenue from network-based advertisements") both add conditions
   beyond their CC deeds. The CC deeds themselves permit verbatim
   republication with attribution; the guidelines add selection and
   purpose conditions an automated engine cannot meet story by
   story. This audit does not resolve that tension — it records it.
   The Conversation is currently the only live Mode A publisher
   (8 published articles).
2. **VOA wire content** (§1b): needs a wire-credit filter before
   VOA can be a retire-summaries gate candidate.
3. **Images on Mode A articles.** CC outlets' images are excluded
   (§1c) and VOA/EC images are excluded (§1b/§1c). The site's
   "every article must carry its image" rule therefore cannot be
   met from the source's own photos for these outlets; the
   pipeline must use another lawful image source or run imageless
   for them. US federal sources' images remain allowed.
4. **European Parliament basis label.** The registry records
   `europarl-news` as `public_domain`; EU material is not US
   public domain — the accurate label is EU reuse policy. The flag
   was left as-is this pass (no primary EP source re-checked);
   re-verify before relying on it for new EU sources.

## 4. Candidates NOT added (licence or feed not verified)

| Candidate | Why not added |
|---|---|
| Wikinews (re-enable) | Licence verified (CC BY 2.5/4.0) but project closed and made read-only 4 May 2026 — no new articles — and its feed 404s since Aug 2024. Stays inactive. |
| UK government — gov.uk news | Licence verified: Crown material reusable under the Open Government Licence v3.0 with attribution (https://www.nationalarchives.gov.uk/doc/open-government-licence/version/3/). Feed URL NOT verified — no gov.uk news Atom URL surfaced in search, and the feed was not fetched. Do not add until the runner verifies a gov.uk announcements Atom feed. |
| National Science Foundation | US federal (PD) but no NSF news feed URL verified — nsf.gov/rss is a landing page, not a feed. Not added. |
| Any other commercial publisher | No commercial publisher permits verbatim republication. Not added, by policy. |

## 5. Feed verification method (honest record)

No feed in §1 was fetched from this VM: the VM's egress 403s
prove nothing about feeds, and two direct text fetches were
blocked at the fetch layer (texastribune.org blocked by policy;
war.gov returned 403 to the fetcher). Feed liveness above rests on
independent live probes quoted per source (Inoreader analytics,
Zetfeed, PPN World, rugbrain probe records, ORBIT2036 registry,
officially.news imports — all Nov 2026 or Oct 2026). New sources
seed with NO verification record (`--no-verify`); the GitHub
Actions runner re-verifies each feed on collect, and any feed that
fails there stays unverified until fixed.
