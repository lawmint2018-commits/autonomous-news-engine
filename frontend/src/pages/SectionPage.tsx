import { useTranslation } from 'react-i18next'
import { SECTION_IDS, useContent, type LStory } from '../data/content'
import { Headline, Kicker, Meta, Photo } from '../components/ui'

export function GridCard({ s }: { s: LStory }) {
  return (
    <article>
      <Photo s={s} sizes="(max-width: 560px) 100vw, (max-width: 1000px) 50vw, 400px" />
      <Kicker s={s} />
      <Headline s={s} className="h-m" />
      <p className="dek">{s.dek}</p>
      <Meta s={s} save />
    </article>
  )
}

export default function SectionPage({ id }: { id: string }) {
  const { t } = useTranslation()
  const { stories, sec, fmt } = useContent()
  const list = (id === 'explainers' ? stories.filter(s => s.format === 'explainer') : stories.filter(s => s.section === id)).sort((a, b) => b.ts - a.ts)
  const [first, ...rest] = list
  const s = sec(id)
  return (
    <>
      <title>{`${s.name}: USNews7`}</title>
      <div className="band dk">
        <header className="wrap sh">
          <nav className="crumbs" aria-label={t('breadcrumb')}><a href="#">{t('home')}</a><span aria-hidden="true">/</span><span>{s.name}</span></nav>
          <h1>{s.name}</h1>
          <div className="sh-row">
            <p className="sh-desc">{s.desc}</p>
            <p className="sh-count">{t('storyCount', { count: list.length })}{first ? `, ${t('latestAt', { time: fmt.ago(first.ts) })}` : ''}</p>
          </div>
          <div className="chips" aria-label={t('otherSections')}>
            {SECTION_IDS.map(x => <a key={x} className="chip" href={`#${x}`} aria-current={x === id ? 'page' : undefined}>{sec(x).name}</a>)}
          </div>
        </header>
      </div>
      <div className="wrap">
        {first && (
          <article className="s-lead">
            <Photo s={first} sizes="(max-width: 1000px) 100vw, 700px" eager />
            <div>
              <Kicker s={first} />
              <Headline s={first} as="h2" className="h-l" />
              <p className="dek">{first.dek}</p>
              <Meta s={first} save />
            </div>
          </article>
        )}
        <div className="grid3">{rest.map(x => <GridCard key={x.id} s={x} />)}</div>
      </div>
      <div className="sec pb-0" />
    </>
  )
}
