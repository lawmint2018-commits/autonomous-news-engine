# USNews7 — redesigned frontend (React 19 + TypeScript + Tailwind v4)

A premium, light-only news website for **USNews7.com**, built with **React 19**,
**TypeScript** and **Vite** (Tailwind v4).

Design: Libre Caslon Display / Text headlines, Libre Franklin body text, red
`#e0182d` accents. Dark masthead, hero, bands and footer chrome is kept as
designed; the reading surface is fixed light (white) and cannot go dark on a
dark-mode OS — see `src/index.css` (Phase 1 note at the top of the file).

## Run it

```bash
npm ci
npm run dev        # local dev server
npm run build      # production build in dist/ (tsc -b && vite build)
npm run preview    # serve the production build
```

## Status — phased redesign (see `~/workspace/usnews7-react-source/INTEGRATION-PLAN.md`)

- **Phase 1 (done):** design tokens + fonts adopted from the demo design.
  Fixed-light reading surface, Caslon/Franklin/logo fonts, Arabic/Urdu faces
  and the Japanese Google Fonts fetch removed. Demo content, i18n, newsletter,
  markets and fake read counts are still present in the code at this stage —
  they are removed/wired to real data in Phases 2–3. Do not deploy as-is.
- **Phase 2:** data adapter — real `newsroom.json` replaces the demo content.
- **Phases 3–7:** home, sections/topics, article page, saved/trust/404/search/
  menu/footer, then SEO + deploy + live verification.

## Preserved from the previous frontend

- `public/_redirects`, `public/_headers`, `public/BingSiteAuth.xml`,
  `public/google073c89f16635f0ab.html`, `public/og-image.png`,
  `public/usnews7-logo.png` — carried over unchanged (checksums verified).
- The previous frontend's README is preserved verbatim in
  `README-previous-frontend.md` (its design, routing and data notes describe
  the pre-redesign app and are kept for reference only).
