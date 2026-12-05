// Language switcher (owner order, Dec 5 ~10:47 PKT): the top 30
// languages by total speakers worldwide (Ethnologue 2026), so a
// visitor can read the whole site in their language.
//
// How it works (zero budget, free only): the switcher navigates to
// Google Translate's website-translation proxy
// (`usnews7-com.translate.goog`) for the current page. Google's
// proxy fetches the page, translates the whole rendered page —
// nav, buttons, labels, footer AND the news articles — in the
// visitor's browser, and rewrites the page's links so the visitor
// keeps browsing the whole site translated. English navigates back
// to the original usnews7.com URL. No API key, no paid service, no
// widget script.
//
// Why the proxy, not a widget: Google's embeddable Website
// Translator widget (`translate_a/element.js`) is DEAD for new
// sites — Google ended support on 1 October 2026 (and it was
// closed to new commercial sites since 2020); the script still
// answers HTTP 200 but nothing promises it keeps working. The
// GTranslate free widget works but its terms exclude commercial
// use, and this site is a commercial news site (AdSense goal), so
// it is not an option. The Cloud Translation API is $20 per
// million characters after 500k free/month — translating 1,377
// articles into 30 languages is orders of magnitude beyond the
// free tier and needs a billed Cloud project. The consumer Google
// Translate site and its proxy are NOT affected by the widget
// shutdown (verified Dec 5: the proxy serves usnews7.com with
// Google's translate scripts, 200).
//
// Trade-offs, stated plainly: the visitor leaves usnews7.com (the
// URL becomes usnews7-com.translate.goog) — that is inherent to
// the proxy; the SPA's client-side navigation under the proxy may
// leave freshly-rendered content untranslated for a beat (the
// proxy's script observes DOM mutations and translates them, but
// it is not instant); Google gives no guarantee on the proxy URL
// format. The static pages (articles, sections, topics — the bulk
// of the site) are server-rendered HTML and translate fully.
//
// The list: the owner's 25 named languages plus the next 5 by
// speaker count (Hausa, Punjabi, Tagalog, Korean, Persian), all
// ordered by total speakers. Javanese (69M) and Amharic (78M) are
// the next by count after these 30.
export interface Language {
  code: string
  name: string
  native: string
}

export const LANGUAGES: Language[] = [
  { code: 'en', name: 'English', native: 'English' },
  { code: 'zh-CN', name: 'Mandarin Chinese', native: '中文' },
  { code: 'hi', name: 'Hindi', native: 'हिन्दी' },
  { code: 'es', name: 'Spanish', native: 'Español' },
  { code: 'ar', name: 'Arabic', native: 'العربية' },
  { code: 'fr', name: 'French', native: 'Français' },
  { code: 'bn', name: 'Bengali', native: 'বাংলা' },
  { code: 'pt', name: 'Portuguese', native: 'Português' },
  { code: 'id', name: 'Indonesian', native: 'Bahasa Indonesia' },
  { code: 'ur', name: 'Urdu', native: 'اردو' },
  { code: 'ru', name: 'Russian', native: 'Русский' },
  { code: 'de', name: 'German', native: 'Deutsch' },
  { code: 'ja', name: 'Japanese', native: '日本語' },
  { code: 'mr', name: 'Marathi', native: 'मराठी' },
  { code: 'te', name: 'Telugu', native: 'తెలుగు' },
  { code: 'ha', name: 'Hausa', native: 'Hausa' },
  { code: 'tr', name: 'Turkish', native: 'Türkçe' },
  { code: 'pa', name: 'Punjabi', native: 'ਪੰਜਾਬੀ' },
  { code: 'tl', name: 'Tagalog', native: 'Tagalog' },
  { code: 'ta', name: 'Tamil', native: 'தமிழ்' },
  { code: 'vi', name: 'Vietnamese', native: 'Tiếng Việt' },
  { code: 'ko', name: 'Korean', native: '한국어' },
  { code: 'fa', name: 'Persian', native: 'فارسی' },
  { code: 'th', name: 'Thai', native: 'ไทย' },
  { code: 'it', name: 'Italian', native: 'Italiano' },
  { code: 'gu', name: 'Gujarati', native: 'ગુજરાતી' },
  { code: 'kn', name: 'Kannada', native: 'ಕನ್ನಡ' },
  { code: 'pl', name: 'Polish', native: 'Polski' },
  { code: 'uk', name: 'Ukrainian', native: 'Українська' },
  { code: 'ml', name: 'Malayalam', native: 'മലയാളം' },
]

export const LANGUAGE_CODES = new Set(LANGUAGES.map(l => l.code))

// The language the current page is rendered in: 'en' on
// usnews7.com, the `_x_tr_tl` target on the translate.goog proxy.
export function currentLanguage(): string {
  const u = new URL(window.location.href)
  if (u.hostname.endsWith('.translate.goog')) {
    const tl = u.searchParams.get('_x_tr_tl')
    if (tl && LANGUAGE_CODES.has(tl)) return tl
  }
  return 'en'
}

// The URL for the current page in the given language. English is
// the original usnews7.com URL; any other language is Google's
// translate.goog proxy for the same path (and hash, so an SPA route
// survives the switch).
export function languageUrl(code: string): string {
  const u = new URL(window.location.href)
  const path = u.pathname
  const hash = u.hash
  if (code === 'en') return 'https://usnews7.com' + path + hash
  return 'https://usnews7-com.translate.goog' + path +
    '?_x_tr_sl=en&_x_tr_tl=' + encodeURIComponent(code) +
    '&_x_tr_hl=' + encodeURIComponent(code) + hash
}

export function goLanguage(code: string) {
  if (!LANGUAGE_CODES.has(code)) code = 'en'
  const target = languageUrl(code)
  if (target !== window.location.href) window.location.href = target
}
