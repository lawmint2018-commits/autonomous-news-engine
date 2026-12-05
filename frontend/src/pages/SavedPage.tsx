import { t } from '../i18n/en'
import { Bookmark } from 'lucide-react'
import { useContent } from '../data/content'
import { goTo } from '../lib/router'
import { usePrefs } from '../state/store'
import { Headline, Kicker, Meta, Photo, useSaveToggle } from '../components/ui'
import { savedExcerpt } from '../lib/format'

export default function SavedPage() {
  const { by } = useContent()
  const ids = usePrefs(s => s.saved)
  const toggle = useSaveToggle()
  const list = ids.map(id => by[id]).filter(Boolean)
  return (
    <>
      <title>{`${t('savedStories')}: USNews7`}</title>
      <div className="band dk">
        <header className="wrap sh">
          <nav className="crumbs" aria-label={t('breadcrumb')}><a href="#">{t('home')}</a><span aria-hidden="true">/</span><span>{t('saved')}</span></nav>
          <h1>{t('savedStories')}</h1>
          {/* Phase 8 (story counts, Dec 5, owner order): no story
              count is shown anywhere. */}
          <div className="sh-row"><p className="sh-desc">{list.length ? t('savedDesc') : t('savedEmptyDesc')}</p></div>
        </header>
      </div>
      <div className="wrap saved-list">
        {list.length ? list.map(s => (
          <article className="rv" key={s.id}>
            <div>
              <Kicker s={s} />
              <Headline s={s} className="h-m" />
              {/* Phase 8 (A8.2): the dek of a Mode A blog story is a
                  run-on (byline + date + lede, no breaks) — the
                  saved card shows the first complete-sentence Key
                  Point instead (the lede), falling back to the dek. */}
              <p className="dek">{savedExcerpt(s)}</p>
              <Meta s={s} />
              <button type="button" className="btn btn-line" onClick={() => toggle(s.id)}><Bookmark size={16} fill="currentColor" /><span>{t('remove')}</span></button>
            </div>
            <Photo s={s} sizes="200px" />
          </article>
        )) : (
          <div className="empty">
            <p>{t('savedEmpty')}</p>
            <a className="btn btn-solid" href="#" onClick={e => goTo('#', 'today', e)}>{t('startWith')}</a>
          </div>
        )}
      </div>
      <div className="sec pb-0" />
    </>
  )
}
