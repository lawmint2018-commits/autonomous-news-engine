export type Dir = 'ltr' | 'rtl'

export interface Lang {
  code: string
  name: string
  english: string
  locale: string
  speech: string
  dir: Dir
}

/** English plus the languages of the main tier-1 reader markets, and Arabic and Urdu. */
export const LANGS: Lang[] = [
  { code: 'en', name: 'English', english: 'English', locale: 'en-US', speech: 'en-US', dir: 'ltr' },
  { code: 'es', name: 'Español', english: 'Spanish', locale: 'es-ES', speech: 'es-ES', dir: 'ltr' },
  { code: 'fr', name: 'Français', english: 'French', locale: 'fr-FR', speech: 'fr-FR', dir: 'ltr' },
  { code: 'de', name: 'Deutsch', english: 'German', locale: 'de-DE', speech: 'de-DE', dir: 'ltr' },
  { code: 'it', name: 'Italiano', english: 'Italian', locale: 'it-IT', speech: 'it-IT', dir: 'ltr' },
  { code: 'nl', name: 'Nederlands', english: 'Dutch', locale: 'nl-NL', speech: 'nl-NL', dir: 'ltr' },
  { code: 'ja', name: '日本語', english: 'Japanese', locale: 'ja-JP', speech: 'ja-JP', dir: 'ltr' },
  { code: 'ar', name: 'العربية', english: 'Arabic', locale: 'ar-u-nu-latn', speech: 'ar', dir: 'rtl' },
  { code: 'ur', name: 'اردو', english: 'Urdu', locale: 'ur-PK-u-nu-latn', speech: 'ur-PK', dir: 'rtl' },
]

export const langOf = (code: string) => LANGS.find(l => l.code === code) ?? LANGS[0]
