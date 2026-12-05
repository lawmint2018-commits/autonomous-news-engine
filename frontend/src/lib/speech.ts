import { useSpeech } from '../state/store'

/** Read a list of passages aloud with the browser voice; returns false when audio is unavailable. English-only. */
export function speak(parts: string[], kind: 'brief' | 'story'): boolean {
  const synth = typeof window !== 'undefined' ? window.speechSynthesis : undefined
  if (!synth || typeof SpeechSynthesisUtterance === 'undefined') return false
  try {
    synth.cancel()
    const set = useSpeech.getState().set
    parts.forEach((text, i) => {
      const u = new SpeechSynthesisUtterance(text)
      u.lang = 'en-US'
      u.rate = 1.02
      u.onstart = () => { if (useSpeech.getState().speaking === kind) set({ part: i }) }
      if (i === parts.length - 1) u.onend = () => { if (useSpeech.getState().speaking === kind) stopSpeech() }
      synth.speak(u)
    })
    set({ speaking: kind, part: -1 })
    return true
  } catch {
    return false
  }
}

export function stopSpeech() {
  try { window.speechSynthesis?.cancel() } catch { /* nothing to stop */ }
  useSpeech.getState().set({ speaking: null, part: -1 })
}
