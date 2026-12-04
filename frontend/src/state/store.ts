import { create } from 'zustand'
import { createJSONStorage, persist, type StateStorage } from 'zustand/middleware'

/** localStorage can be missing or throw inside sandboxed frames; fall back to memory. */
const memory = new Map<string, string>()
const safeStorage: StateStorage = {
  getItem: k => { try { return localStorage.getItem(k) } catch { return memory.get(k) ?? null } },
  setItem: (k, v) => { try { localStorage.setItem(k, v) } catch { memory.set(k, v) } },
  removeItem: k => { try { localStorage.removeItem(k) } catch { memory.delete(k) } },
}

export type TextSize = 's' | 'm' | 'l'

interface Prefs {
  saved: string[]
  textSize: TextSize
  lang: string
  toggleSave: (id: string) => boolean
  cycleSize: () => TextSize
  setLang: (code: string) => void
}

export const usePrefs = create<Prefs>()(
  persist(
    (set, get) => ({
      saved: [],
      textSize: 'm',
      lang: 'en',
      toggleSave: id => {
        const on = !get().saved.includes(id)
        set({ saved: on ? [...get().saved, id] : get().saved.filter(x => x !== id) })
        return on
      },
      cycleSize: () => {
        const next: TextSize = get().textSize === 'm' ? 'l' : get().textSize === 'l' ? 's' : 'm'
        set({ textSize: next })
        return next
      },
      setLang: code => set({ lang: code }),
    }),
    { name: 'usn7-prefs', storage: createJSONStorage(() => safeStorage) },
  ),
)

interface Toast { msg: string; id: number; show: (msg: string) => void }
export const useToast = create<Toast>(set => ({
  msg: '',
  id: 0,
  show: msg => set(s => ({ msg, id: s.id + 1 })),
}))

interface UI {
  search: boolean
  menu: boolean
  slide: number
  setSearch: (v: boolean) => void
  setMenu: (v: boolean) => void
  setSlide: (n: number) => void
}
export const useUI = create<UI>(set => ({
  search: false,
  menu: false,
  slide: 0,
  setSearch: v => set({ search: v }),
  setMenu: v => set({ menu: v }),
  setSlide: n => set({ slide: n }),
}))

interface Speech { speaking: null | 'brief' | 'story'; part: number; set: (s: Partial<Pick<Speech, 'speaking' | 'part'>>) => void }
export const useSpeech = create<Speech>(set => ({ speaking: null, part: -1, set: s => set(s) }))
