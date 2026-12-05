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
  let out = (cut === -1 ? credit : credit.slice(0, cut)).trim()
  // A bare Commons filename is not a readable work title
  // ("File:Sarcophage de Judith de Bretagne.jpg" by Stanzilla):
  // drop the "File:" prefix and the image extension, keeping the
  // work name and the photographer. The attribution is preserved.
  out = out.replace(/^"?(?:File|Image):/i, '').replace(/\.(jpe?g|png|webp|svg|gif|tiff?)"?$/i, '').trim()
  // No leading-quote strip: a quoted work title ("Test photo" by
  // Jane Doe) keeps its opening quote — the "File:" regex above
  // already consumes the quote when one precedes "File:", so there
  // is no stray quote to remove.
  return out
}

// Saved-card excerpt (Phase 8, A8.2): the dek of a Mode A blog
// story is a run-on of byline + date + lede with no breaks
// ("Written by Michelle Minitti … Earth planning date: Friday,
// Dec. 4, 2026 When Curiosity …"), so it reads as one breathless
// fragment on a saved card. Use the first Key Point that is a
// complete sentence instead — the Key Points are the first
// sentences of the first paragraphs, so the first complete one is
// the lede. Falls back to the dek (most stories have a clean dek).
export function savedExcerpt(s: LStory): string {
  const good = keyPoints(s).find((p) => p.length > 40 && /[.!?]$/.test(p))
  return good ?? s.dek
}

// Near-duplicate text check (Phase 8, A4.9): an excerpt that
// repeats the headline is redundant, even when it is not an
// EXACT match — a Mode A dek often drops a prefix ("The Guardian
// view …" vs "The view …") while repeating the rest word for
// word. Two texts are the same when one contains the other, or
// when ≥80% of the shorter text's words appear in the longer one.
// Uses only the two texts themselves; nothing is invented.
export function isSameText(a: string, b: string): boolean {
  const norm = (t: string) =>
    t.toLowerCase().replace(/[^a-z0-9\s-]/g, '').split(/\s+/).filter(Boolean)
  const wa = norm(a)
  const wb = norm(b)
  if (!wa.length || !wb.length) return false
  const ja = wa.join(' ')
  const jb = wb.join(' ')
  if (ja.includes(jb) || jb.includes(ja)) return true
  const [short, long] = wa.length <= wb.length ? [wa, wb] : [wb, wa]
  const inLong = new Set(long)
  const shared = short.filter((w) => inLong.has(w)).length
  return shared / short.length >= 0.8
}

// Complete a summary item the pipeline's sentence splitter cut
// short — "Earth planning date: Friday, Dec." — from the body
// sentence it prefixes ("Earth planning date: Friday, Dec. 4,
// 2026"). The splitter cuts after an abbreviation period ("Dec."),
// so the summary ends mid-date while the body holds the whole
// sentence. The repair uses ONLY the story's own stored body
// text: an item is completed only when a body string starts with
// it and the remainder is short (no new sentence inside), so a
// bullet is never completed into an unrelated paragraph. This
// also fixes the "4, 2026" spill: without completion, dedupBody
// stripped the truncated prefix from the body and left "4, 2026"
// behind as a stray paragraph.
// Abbreviations whose period the sentence splitter cuts on
// ("Dec." -> "Dec. 4, 2026"). A summary item is only completed
// when it ends with one of these — a plain sentence ending in a
// period is never a truncation, and completing it would let the
// dedup strip a paragraph that merely quotes the sentence.
const ABBREV_ENDINGS = [
  'Jan.', 'Feb.', 'Mar.', 'Apr.', 'May.', 'Jun.', 'Jul.', 'Aug.',
  'Sep.', 'Sept.', 'Oct.', 'Nov.', 'Dec.',
  'Dr.', 'Mr.', 'Mrs.', 'Ms.', 'St.', 'U.S.', 'U.K.', 'D.C.',
  'No.', 'Vol.', 'Fig.', 'Eq.', 'Sec.', 'Ch.', 'Pt.', 'vs.',
  'e.g.', 'i.e.',
]

export function completeSummary(story: LStory): string[] {
  const body = (story.body || []).filter(
    (b): b is string => typeof b === 'string',
  )
  return (story.summary || []).map((item) => {
    // Only an item cut after an abbreviation period can be a
    // truncation; anything else is a whole sentence already.
    const lower = item.toLowerCase()
    if (!ABBREV_ENDINGS.some((a) => lower.endsWith(a.toLowerCase()))) {
      return item
    }
    const hit = body.find((b) => {
      if (b.length <= item.length || !b.startsWith(item)) return false
      const rest = b.slice(item.length).trim()
      // Short continuation, no new sentence inside it.
      return rest.length > 0 && rest.length <= 25 && !rest.includes('. ')
    })
    return hit ?? item
  })
}

// Key points repeat the dek in most stories (the dek is also the
// first summary item and the body's opening line). Drop any point
// identical to the dek, plus exact duplicates; an empty list hides
// the panel. Summary items are completed first (see
// completeSummary), so a Key point never renders truncated.
export function keyPoints(story: LStory): string[] {
  const seen = new Set<string>()
  return completeSummary(story).filter((s) => {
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
