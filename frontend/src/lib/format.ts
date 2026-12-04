/*
 * Small formatting helpers ported from the previous frontend
 * (frontend/src/lib/format.js and frontend/src/pages/Article.jsx
 * at 20bd9dc).
 */

export function initials(name: string): string {
  // A brand-style first word (e.g. "USNews7") supplies both initials:
  // "USNews7 Newsroom" -> "US", not "UN". Normal names are unchanged
  // ("John Smith" -> "JS").
  const first = (name || '').split(' ')[0] || ''
  if (/^[A-Z]{2}/.test(first)) return first.slice(0, 2)
  return name
    .split(' ')
    .map((p) => p[0])
    .slice(0, 2)
    .join('')
}

// Photo credits arrive as a licence dump (up to ~280 chars, e.g.
// "... is licensed under CC BY 2.0. To view a copy of this license,
// visit https://..."). Show the work + photographer only.
export function shortCredit(credit: string): string {
  const cut = credit.search(/\s+is (licensed under|marked with)\b/i)
  return (cut === -1 ? credit : credit.slice(0, cut)).trim()
}
