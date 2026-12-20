import { t } from '../i18n/en'
import { SECTION_IDS, TOPIC_IDS, useContent } from '../data/content'
import { topicById } from '../data/sections'
import { to } from '../lib/router'
import type { LStory } from '../data/types'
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
  const { stories, sec, fmt } = useContent()
  // The Opinion section lists only Nadeem's own columns. Sports/news
  // items filed under 'opinion' by the pipeline are not opinion
  // pieces; they keep their own sections/topics elsewhere.
  const list = stories
    .filter(s => s.section === id && (id !== 'opinion' || s.author === 'nadeem'))
    .sort((a, b) => b.ts - a.ts)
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
            {/* Phase 8 (story counts, Dec 5, owner order): no story
                count is shown anywhere — only the "latest" time
                stays, and only when there is a story. */}
            {first ? <p className="sh-count">{t('latestAt', { time: fmt.ago(first.ts) })}</p> : null}
          </div>
          <div className="chips" aria-label={t('otherSections')}>
            {SECTION_IDS.map(x => <a key={x} className="chip" href={to.section(x)} aria-current={x === id ? 'page' : undefined}>{sec(x).name}</a>)}
          </div>
        </header>
      </div>
      <div className="wrap">
        {first ? (
          <>
            <article className="s-lead">
              <Photo s={first} sizes="(max-width: 1000px) 100vw, 700px" eager />
              <div>
                <Kicker s={first} />
                <Headline s={first} as="h2" className="h-l" />
                <p className="dek">{first.dek}</p>
                <Meta s={first} save />
              </div>
            </article>
            <div className="grid3">{rest.map(x => <GridCard key={x.id} s={x} />)}</div>
          </>
        ) : (
          <div className="empty"><p>{t('noSectionStories', { name: s.name })}</p></div>
        )}
      </div>
      <div className="sec pb-0" />
    </>
  )
}

/*
 * War / conflict topic page (Phase 4). The new design has no topic
 * concept, so this adapts SectionPage: the same lead + grid layout,
 * eyebrow "War & Conflicts", filtered on the story's `topics` list
 * (not its section — a story keeps its section and gains a topic).
 * Topics are real indexed URLs (/topic/<slug>/); the hash spellings
 * (#topic-<id>) still parse as legacy fallbacks via the router.
 */
export function TopicPage({ id }: { id: string }) {
  const { stories, fmt } = useContent()
  const topic = topicById[id]
  const list = stories.filter(s => s.topics.includes(id)).sort((a, b) => b.ts - a.ts)
  const [first, ...rest] = list
  const name = topic?.name ?? id
  const desc = topic?.blurb ?? ''
  return (
    <>
      <title>{`${name}: USNews7`}</title>
      <div className="band dk">
        <header className="wrap sh">
          <nav className="crumbs" aria-label={t('breadcrumb')}><a href="#">{t('home')}</a><span aria-hidden="true">/</span><span>{t('warConflicts')}</span><span aria-hidden="true">/</span><span>{name}</span></nav>
          <p className="kick"><span>{t('warConflicts')}</span></p>
          <h1>{name}</h1>
          <div className="sh-row">
            <p className="sh-desc">{desc}</p>
            {/* Phase 8 (story counts, Dec 5, owner order): no story
                count is shown anywhere — only the "latest" time
                stays, and only when there is a story. */}
            {first ? <p className="sh-count">{t('latestAt', { time: fmt.ago(first.ts) })}</p> : null}
          </div>
          <div className="chips" aria-label={t('otherTopics')}>
            {TOPIC_IDS.map(x => <a key={x} className="chip" href={to.topic(x)} aria-current={x === id ? 'page' : undefined}>{topicById[x].name}</a>)}
          </div>
        </header>
      </div>
      <div className="wrap">
        {first ? (
          <>
            <article className="s-lead">
              <Photo s={first} sizes="(max-width: 1000px) 100vw, 700px" eager />
              <div>
                <Kicker s={first} />
                <Headline s={first} as="h2" className="h-l" />
                <p className="dek">{first.dek}</p>
                <Meta s={first} save />
              </div>
            </article>
            <div className="grid3">{rest.map(x => <GridCard key={x.id} s={x} />)}</div>
          </>
        ) : (
          <div className="empty"><p>{t('noSectionStories', { name })}</p></div>
        )}
      </div>
      <div className="sec pb-0" />
    </>
  )
}
