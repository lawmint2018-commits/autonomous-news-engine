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
  toggleSave: (id: string) => boolean
  cycleSize: () => TextSize
}

// Captured during store creation so the rehydration hook below can
// write without referencing `usePrefs` — the hook runs while the
// store is still being created, when `usePrefs` is unassigned.
let setPrefs: ((partial: Partial<Prefs>) => void) | null = null
let getPrefs: (() => Prefs) | null = null

export const usePrefs = create<Prefs>()(
  persist(
    (set, get) => {
      setPrefs = set
      getPrefs = get
      return {
        saved: [],
        textSize: 'm',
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
      }
    },
    {
      name: 'usn7-prefs',
      storage: createJSONStorage(() => safeStorage),
      // Phase 6: migrate the old frontend's `usnews7:saved` key (a
      // plain array of story ids) into this store on first run, so
      // readers keep their saved stories across the switch. One-shot:
      // the old key is removed once its ids are merged in. Runs on
      // every rehydration but is a no-op once the old key is gone.
      // Phase 8 (A6.5): the static /article/ pages write their dock
      // Save to a DIFFERENT key, `usnews7-saved` (hyphen), so an
      // article-page save never reached #saved — the migration only
      // read the colon key. Read both keys now (and remove both once
      // merged); the hyphen key is the live one, the colon key is
      // the legacy one. Story ids are the article slugs in both.
      onRehydrateStorage: () => state => {
        try {
          // Read BOTH legacy keys (either may hold saves) and merge
          // them together; each is removed once merged.
          const raws = ['usnews7:saved', 'usnews7-saved']
            .map(k => safeStorage.getItem(k))
            .filter((r): r is string => typeof r === 'string')
          if (raws.length === 0) return
          const current = state?.saved ?? getPrefs?.().saved ?? []
          const merged = [...new Set([...current, ...raws.flatMap(raw => {
            try {
              const old: unknown = JSON.parse(raw)
              return Array.isArray(old)
                ? old.filter((id): id is string => typeof id === 'string')
                : []
            } catch { return [] }
          })])]
          safeStorage.removeItem('usnews7:saved')
          safeStorage.removeItem('usnews7-saved')
          if (merged.length !== current.length) setPrefs?.({ saved: merged })
        } catch {
          /* Corrupt old key: leave the new store as-is. */
        }
      },
    },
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
