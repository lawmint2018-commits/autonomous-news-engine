import { useEffect, useState, type ElementType, type SVGProps } from 'react'
import { Bookmark } from 'lucide-react'
import { t } from '../i18n/en'
import { useContent } from '../data/content'
import type { LStory } from '../data/types'
import { storyHref, to } from '../lib/router'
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

/*
 * Real photo URLs. The demo built `photos/<slug>-720.webp` paths from a
 * bare slug; real stories carry a full `image` URL (a raw.githubusercontent
 * URL, a deploy-relative /images/*.jpg, or a remote feed URL) and an
 * `imageThumb` small variant with measured widths. A story with no image
 * returns null — callers render no <img> at all, never a broken-image icon.
 */
export const imgSrc = (s: LStory): { src: string; srcSet?: string } | null => {
  if (!s.image) return null
  const thumb = s.imageThumb
  if (!thumb || thumb === s.image) return { src: s.image }
  return { src: s.image, srcSet: `${thumb} ${s.thumbWidth || 720}w, ${s.image} ${s.imageWidth || 1280}w` }
}

export function Img({ s, sizes, eager, className }: { s: LStory; sizes: string; eager?: boolean; className?: string }) {
  const src = imgSrc(s)
  if (!src) return null
  return (
    <img className={className} {...src} sizes={sizes} alt={s.imageAlt} width={s.imageWidth} height={s.imageHeight}
      loading={eager ? 'eager' : 'lazy'} fetchPriority={eager ? 'high' : undefined} decoding="async" />
  )
}

export function Photo({ s, sizes, ratio = 'r32', eager }: { s: LStory; sizes: string; ratio?: string; eager?: boolean }) {
  if (!s.image) return null
  return <a className={`ph ${ratio}`} href={storyHref(s.id)} tabIndex={-1} aria-hidden="true"><Img s={s} sizes={sizes} eager={eager} /></a>
}

export function Kicker({ s, liveLabel, extra, live }: { s: LStory; liveLabel?: string; extra?: string; live?: boolean }) {
  const { sec } = useContent()
  // `live` overrides the per-story flag: real per-story `live` is
  // always false, so a story the live wire points at passes live
  // explicitly (StoryPage computes it from the live array).
  const showLive = live ?? s.live
  return (
    <div className="kick">
      <a href={to.section(s.section)}>{sec(s.section).name}</a>
      {showLive ? <span className="tag tag-live">{liveLabel ?? t('live')}</span>
        : extra ? <span className="tag">{extra}</span> : null}
    </div>
  )
}

/*
 * A headline's text with hyphenated compounds kept whole (Phase 8,
 * A4.6/A4.10): a token containing a hyphen ("Mar-a-Lago",
 * "under-16s", "Israeli-Palestinian") is wrapped in a nowrap span
 * so the line never breaks after the hyphen — the break reads as a
 * mid-word split. The token text itself is unchanged (the title
 * stays verbatim); only the wrapping is constrained. Tokens longer
 * than 24 characters are left alone — a very long compound must
 * still be allowed to break rather than overflow a narrow card.
 */
export function TitleText({ title }: { title: string }) {
  const parts = title.split(/(\s+)/)
  return (
    <>
      {parts.map((p, i) =>
        p.includes('-') && p.length <= 24 && !/^\s+$/.test(p) ? (
          <span className="nb" key={i}>{p}</span>
        ) : (
          <span key={i}>{p}</span>
        ),
      )}
    </>
  )
}

export function Headline({ s, as: Tag = 'h3', className = '' }: { s: LStory; as?: ElementType; className?: string }) {
  return <Tag className={`hl ${className}`}><a href={storyHref(s.id)}><TitleText title={s.title} /></a></Tag>
}

export function useSaveToggle() {
  const toggle = usePrefs(s => s.toggleSave)
  const show = useToast(s => s.show)
  return (id: string) => show(toggle(id) ? t('savedToast') : t('removedToast'))
}

export function SaveButton({ s, label, className = '' }: { s: LStory; label?: boolean; className?: string }) {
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
  const { author, fmt } = useContent()
  const name = author(s.author).name
  return (
    <div className="meta">
      {by && <span className="by">{prefix ? t('by', { name }) : name}</span>}
      {time && <time className="rt" dateTime={new Date(s.ts).toISOString()}>{fmt.ago(s.ts)}</time>}
      <span className="rt">{t('minRead', { n: s.readMins })}</span>
      {save && <SaveButton s={s} />}
    </div>
  )
}

// Phase 8 (story counts, Dec 5, owner order): no story count is
// shown anywhere — the saved-stories badge number on the bookmark
// icon is gone. The bookmark itself stays; the saved page lists
// the stories.
export function SavedCount() {
  return null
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
