import type { LStory } from '../data/types'

/*
 * Search scoring, ported from the old frontend's CommandPalette
 * (frontend/src/components/CommandPalette.jsx at 20bd9dc) and kept
 * as-is for the redesign (plan §8): title +6, dek +3,
 * section/author +4, body +1 per term — every term must hit
 * somewhere, or the story scores 0. Real data has no `format`
 * field, so the +4 bucket is section + author only. Body blocks
 * are `string | {type:'h'|'quote', text}`. Pure function — no DOM,
 * so the gate scripts can run it against the real newsroom in Node.
 */
export function scoreStory(s: LStory, terms: string[], secName: string, authorName: string): number {
  const title = s.title.toLowerCase()
  const dek = s.dek.toLowerCase()
  const extra = `${secName} ${authorName}`.toLowerCase()
  const body = s.body.map(b => (typeof b === 'string' ? b : b.text)).join(' ').toLowerCase()
  let total = 0
  for (const term of terms) {
    const hit = (title.includes(term) ? 6 : 0) + (dek.includes(term) ? 3 : 0) + (extra.includes(term) ? 4 : 0) + (body.includes(term) ? 1 : 0)
    if (!hit) return 0
    total += hit
  }
  return total
}
