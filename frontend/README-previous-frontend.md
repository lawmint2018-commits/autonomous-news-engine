# USNews7

A premium, light-only news website for **USNews7.com**, built with **React 19** and **Vite**.

Design: Instrument Serif headlines over real photography, Inter Tight for the interface and Newsreader for reading. The logo is a red 7 tile with two stripes and a star cut into it, next to a wordmark that pairs a bold "US" with an italic serif "News" (`src/components/Logo.jsx`).

All content on the live site is real: published engine articles only, with
their stored photos. There is no sample content anywhere in this app — the
original demo's fictional stories, authors, markets and read counts were
removed when the app was wired to the engine (see "Real content" below).

## Run it

```bash
npm install
npm run dev        # local dev server (needs a newsroom.json — see below)
npm run build      # production build in dist/
npm run preview    # serve the production build
```

`vite build --mode artifact` produces a fully self-contained build, with fonts inlined into the CSS.

Local dev needs real data: generate it from a database copy with
`python -m backend.app.sitegen.build --db <copy-of-data/ane.db> --out <dir>`
from the repo root, then copy `<dir>/data/newsroom.json` to
`frontend/public/data/newsroom.json` and `<dir>/images/` to
`frontend/public/images/` before `npm run dev`.

## What's on the site

- **Home.** An editorial masthead, then a full-width cover photo with the lead headline set on it and the latest updates beside the summary. Below that: **Today's 7**, an index of seven stories whose preview photo changes as you hover over each one. Then Top stories, the Latest feed with section filters, an audio briefing read aloud by the browser, Opinion and Explainers (only when such stories exist) and the newsletter signup. A compact header slides in once you scroll.
- **Article.** Reading progress bar, Key points box and live coverage on live stories. A floating toolbar lets readers listen (text-to-speech), save, share and change the text size. Pages end with "More in this section" and "Up next". Every article carries its origin: the original publisher, and whether the text is the publisher's full text or an independent summary written by USNews7.
- **Section pages.** Latest first. Sections with no stories are hidden from navigation until the engine publishes into them.
- **Saved.** Bookmarks are kept on the device.
- **Search.** Open it with **⌘K / Ctrl K** or `/`. It searches headlines, summaries, sections, writers and story text, highlights matches and works from the keyboard.
- **Phones.** An app-style bottom tab bar (Home, Latest, Search, Saved).

## React 19 features in use

| Feature | Where |
| --- | --- |
| `use(promise)` + `<Suspense>` | `App.jsx` loads the newsroom data (`lib/api.js`) |
| `use(Context)` and `<Context value>` as a provider | `lib/store.jsx` |
| `useOptimistic` | `SaveButton` in `components/Stories.jsx` |
| `useActionState` + `<form action>` | Newsletter in `components/Bands.jsx` |
| `useTransition` | Latest filters and "Show more" |
| `useDeferredValue(value, initial)` | Search palette |
| `<Activity>` (19.2) | Keeps the homepage mounted while you read an article (live feed, filters, scroll position) |
| `useEffectEvent` (19.2) | Live updates |
| `<title>` / `<meta>` in components | Each page sets its own document title |

Pages also cross-fade on navigation using the View Transitions API, where the browser supports it.

## Real content

- **Stories:** `loadRaw()` in `src/lib/api.js` fetches `/data/newsroom.json`,
  generated from the live engine database by `backend/app/sitegen/newsroom.py`
  on every deploy. Every story is a real published article: `id` is the
  article slug, `published` is the real absolute timestamp, `readMins` comes
  from the real word count, and the body is the real Mode A full text or the
  real Mode C independent summary, split into paragraphs with the writer's
  section headings as subheads. Quotes are never invented — the bridge emits
  no pull-quote blocks at all.
- **Authors:** the author of every story is its real original publisher
  (e.g. BBC News), credited as "Original publisher". There are no invented
  bylines.
- **Photos:** each story's image is its real stored photo (`/images/<hash>.jpg`
  plus a thumbnail variant), copied into the deploy by sitegen. No sample
  photos ship with the app.
- **Live updates and ticker:** the freshest real headlines with real times.
- **Deliberately absent:** there is no "Most read" rail (the engine keeps no
  readership data — read counts must never be invented) and no markets strip
  (no markets data source exists). The newsletter form honestly reports that
  signups aren't open yet; it never shows a fake success.
- **Saved stories:** stored in `localStorage`. Change `persistSaved()` to sync them to user accounts.

## Routing

Hash routes work on any static host: `#us`, `#world`, `#story-<id>`, `#saved`.
The engine's old static article URLs (`/article/<slug>/`) keep working: each
one is a redirect page that sends the reader to `/#story-<slug>`.
