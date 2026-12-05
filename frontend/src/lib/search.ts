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
 * Phase 8 (A10.1): a term that hits ONLY in section/author (+4)
 * used to count as a match — a body-word search returned stories
 * that never mention the word (their section or the newsroom
 * author matched instead). A term must hit in title, dek, or body
 * to score at all; section/author only boosts a content hit.
 */
export function scoreStory(s: LStory, terms: string[], secName: string, authorName: string): number {
  const title = s.title.toLowerCase()
  const dek = s.dek.toLowerCase()
  const extra = `${secName} ${authorName}`.toLowerCase()
  const body = s.body.map(b => (typeof b === 'string' ? b : b.text)).join(' ').toLowerCase()
  let total = 0
  for (const term of terms) {
    const content = (title.includes(term) ? 6 : 0) + (dek.includes(term) ? 3 : 0) + (body.includes(term) ? 1 : 0)
    if (!content) return 0
    total += content + (extra.includes(term) ? 4 : 0)
  }
  return total
}
