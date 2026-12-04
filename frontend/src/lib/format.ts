/*
 * Small formatting helpers ported from the previous frontend
 * (frontend/src/lib/format.js and frontend/src/pages/Article.jsx
 * at 20bd9dc).
 */

import type { Block, LStory } from '../data/types'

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

// Key points repeat the dek in most stories (the dek is also the
// first summary item and the body's opening line). Drop any point
// identical to the dek, plus exact duplicates; an empty list hides
// the panel.
export function keyPoints(story: LStory): string[] {
  const seen = new Set<string>()
  return (story.summary || []).filter((s) => {
    if (s === story.dek || seen.has(s)) return false
    seen.add(s)
    return true
  })
}

// Remove `sentence` from the start of `block` when it is the
// block's leading sentence (whitespace/case-insensitive match).
// Returns the remainder, null when the block was exactly the
// sentence, or the block unchanged when it does not open with it
// (including when the sentence is only a prefix of a longer word).
export function stripLeadingSentence(block: string, sentence: string): string | null {
  const words = (sentence || '').trim().split(/\s+/).filter(Boolean)
  if (!words.length) return block
  const esc = (s: string) => s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
  const re = new RegExp(`^\\s*${words.map(esc).join('\\s+')}`, 'i')
  const m = block.match(re)
  if (!m) return block
  const rest = block.slice(m[0].length)
  if (rest && !/^\s/.test(rest)) return block
  const trimmed = rest.trim()
  return trimmed || null
}

// Body blocks with the dek and Key points stripped from the body
// text (Fix 4, 2026-12-03): the dek is the body's first sentence
// and each Key point is the first sentence of a body paragraph, so
// rendering the dek + Key points panel above the full body repeats
// them verbatim. The dek and Key points still render in their own
// places; only the repetition inside the body goes away, at render
// time. The stored body is untouched. A block that IS the dek / a
// Key point is dropped; a paragraph that merely OPENS with one
// keeps its remaining sentences. Subheads are never touched, and
// each sentence is stripped at most once, from the first block that
// opens with it.
export function dedupBody(story: LStory): Block[] {
  const remaining = [...keyPoints(story)]
  const dek = (story.dek || '').trim()
  const out: Block[] = []
  let firstTextSeen = false
  for (const block of story.body || []) {
    if (typeof block !== 'string') {
      out.push(block)
      continue
    }
    let text: string | null = block
    if (!firstTextSeen) {
      firstTextSeen = true
      if (dek) {
        const stripped = stripLeadingSentence(text, dek)
        if (stripped === null) continue
        text = stripped
      }
    }
    for (const point of [...remaining]) {
      const stripped = stripLeadingSentence(text, point)
      if (stripped === text) continue
      remaining.splice(remaining.indexOf(point), 1)
      if (stripped === null) {
        text = null
        break
      }
      text = stripped
    }
    if (text) out.push(text)
  }
  return out
}
