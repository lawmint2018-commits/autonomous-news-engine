import i18n from 'i18next'
import { initReactI18next } from 'react-i18next'
import en from './en'
import type { Pack } from '../data/types'

i18n.use(initReactI18next).init({
  lng: 'en',
  fallbackLng: 'en',
  resources: { en: { translation: en } },
  interpolation: { escapeValue: false },
  returnNull: false,
  returnEmptyString: true,
})

// Each language pack becomes its own chunk, fetched only when a reader picks it.
const loaders = import.meta.glob<{ default: Pack }>('./packs/*.json')

export const available = (code: string) => code === 'en' || `./packs/${code}.json` in loaders

export async function loadPack(code: string): Promise<Pack | null> {
  if (code === 'en') return null
  const load = loaders[`./packs/${code}.json`]
  if (!load) throw new Error(`No pack for ${code}`)
  const pack = (await load()).default
  i18n.addResourceBundle(code, 'translation', pack.ui, true, true)
  return pack
}

export default i18n
