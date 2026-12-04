import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import './index.css'
import i18n, { available, loadPack } from './i18n'
import { usePrefs } from './state/store'
import { ContentProvider } from './data/content'
import App from './App'

// Open in the reader's last language without flashing English first.
const stored = usePrefs.getState().lang
let initialPack = null
if (stored !== 'en' && available(stored)) {
  try {
    initialPack = await loadPack(stored)
    await i18n.changeLanguage(stored)
  } catch {
    usePrefs.getState().setLang('en')
  }
}

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <ContentProvider initialPack={initialPack}>
      <App />
    </ContentProvider>
  </StrictMode>,
)
