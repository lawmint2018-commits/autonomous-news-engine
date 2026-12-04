import { useEffect, useState, type ElementType, type SVGProps } from 'react'
import { useTranslation } from 'react-i18next'
import { Bookmark } from 'lucide-react'
import { steps, useContent, type LStory } from '../data/content'
import { storyHref } from '../lib/router'
import { usePrefs, useToast } from '../state/store'

/** The red 7 badge, kept exactly as the brand drew it. */
export function Mark(props: SVGProps<SVGSVGElement>) {
  return (
    <svg viewBox="0 0 40 40" aria-hidden="true" {...props} className={`mark ${props.className ?? ''}`}>
      <rect width="40" height="40" rx="11" fill="#E0182D" />
      <path d="M9.5 9.2H30.8V14.1L20.6 31.2H14.3L24.3 14.6H9.5Z" fill="#fff" />
      <rect x="17" y="19.6" width="15" height="1.7" fill="#E0182D" />
      <rect x="17" y="24.2" width="15" height="1.7" fill="#E0182D" />
      <polygon points="12.40,21.50 13.31,23.95 15.92,24.06 13.87,25.68 14.57,28.19 12.40,26.75 10.23,28.19 10.93,25.68 8.88,24.06 11.49,23.95" fill="#fff" />
    </svg>
  )
}

export function Logo() {
  return (
    <span className="logo" dir="ltr">
      <span className="logo-word" aria-hidden="true"><span className="logo-us">US</span><span className="logo-news">News</span></span>
      <Mark className="logo-mark" />
      <span className="sr">USNews7</span>
    </span>
  )
}

const WIDE: Record<string, number> = { 'city-train': 853, 'coffee-table': 853, 'elevated-train': 850, 'marble-colonnade': 960 }
export const FOCUS: Record<string, string> = { 'gulf-skyline': '50% 78%', 'elevated-train': '50% 52%', 'coffee-table': '50% 60%', 'river-town-dusk': '50% 70%' }
export const imgSrc = (image: string) => ({
  src: `photos/${image}-720.webp`,
  srcSet: `photos/${image}-720.webp 720w, photos/${image}.webp ${WIDE[image] ?? 1280}w`,
})

export function Img({ s, sizes, eager, className }: { s: LStory; sizes: string; eager?: boolean; className?: string }) {
  return (
    <img className={className} {...imgSrc(s.image)} sizes={sizes} alt={s.imageAlt}
      loading={eager ? 'eager' : 'lazy'} fetchPriority={eager ? 'high' : undefined} decoding="async" />
  )
}

export function Photo({ s, sizes, ratio = 'r32', eager }: { s: LStory; sizes: string; ratio?: string; eager?: boolean }) {
  return <a className={`ph ${ratio}`} href={storyHref(s.id)} tabIndex={-1} aria-hidden="true"><Img s={s} sizes={sizes} eager={eager} /></a>
}

export function Kicker({ s, liveLabel, extra }: { s: LStory; liveLabel?: string; extra?: string }) {
  const { t } = useTranslation()
  const { sec } = useContent()
  const n = steps(s)
  return (
    <div className="kick">
      <a href={`#${s.section}`}>{sec(s.section).name}</a>
      {s.live ? <span className="tag tag-live">{liveLabel ?? t('live')}</span>
        : s.format === 'explainer' ? <span className="tag">{n ? t('stepExplainer', { n }) : t('explainer')}</span>
        : extra ? <span className="tag">{extra}</span> : null}
    </div>
  )
}

export function Headline({ s, as: Tag = 'h3', className = '' }: { s: LStory; as?: ElementType; className?: string }) {
  return <Tag className={`hl ${className}`}><a href={storyHref(s.id)}>{s.title}</a></Tag>
}

export function useSaveToggle() {
  const toggle = usePrefs(s => s.toggleSave)
  const show = useToast(s => s.show)
  const { t } = useTranslation()
  return (id: string) => show(toggle(id) ? t('savedToast') : t('removedToast'))
}

export function SaveButton({ s, label, className = '' }: { s: LStory; label?: boolean; className?: string }) {
  const { t } = useTranslation()
  const saved = usePrefs(st => st.saved.includes(s.id))
  const toggle = useSaveToggle()
  if (!label) {
    return (
      <button className="save" type="button" aria-pressed={saved} aria-label={t('saveStory', { title: s.title })} onClick={() => toggle(s.id)}>
        <Bookmark size={18} strokeWidth={2} />
      </button>
    )
  }
  return (
    <button className={`btn ${className}`} type="button" aria-pressed={saved} onClick={() => toggle(s.id)}>
      <Bookmark size={16} strokeWidth={2} /><span>{saved ? t('savedState') : t('save')}</span>
    </button>
  )
}

export function Meta({ s, by = true, time = true, save = false, prefix = false }: { s: LStory; by?: boolean; time?: boolean; save?: boolean; prefix?: boolean }) {
  const { t } = useTranslation()
  const { author, fmt } = useContent()
  const name = author(s.author).name
  return (
    <div className="meta">
      {by && <span className="by">{prefix ? t('by', { name }) : name}</span>}
      {time && <time dateTime={new Date(s.ts).toISOString()}>{fmt.ago(s.ts)}</time>}
      <span>{t('minRead', { n: s.readMins })}</span>
      {save && <SaveButton s={s} />}
    </div>
  )
}

export function SavedCount() {
  const n = usePrefs(s => s.saved.length)
  return n ? <span className="count">{n}</span> : null
}

export function Toast() {
  const { msg, id } = useToast()
  const [on, setOn] = useState(false)
  useEffect(() => {
    if (!id) return
    setOn(true)
    const h = setTimeout(() => setOn(false), 2600)
    return () => clearTimeout(h)
  }, [id])
  return <div className={`toast ${on ? 'show' : ''}`} role="status" aria-live="polite">{msg}</div>
}
