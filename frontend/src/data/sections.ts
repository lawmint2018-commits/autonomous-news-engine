/*
 * Sections and war/conflict topics, in BBC News menu order (World,
 * U.S., Politics, Business, Tech, Science, Health, Sports, Culture,
 * Opinion — BBC puts World before its home nation; we do the same).
 * Ported from the previous frontend (frontend/src/data/sections.js
 * at 20bd9dc) to TypeScript for the redesign.
 * The engine files every published article into one of these sections
 * (backend/app/services/classifier.py); the frontend never invents a
 * section. A section with no stories stays out of the navigation
 * until the engine publishes into it.
 */

export interface SectionInfo {
  id: string
  name: string
  blurb: string
}

export const SECTIONS: SectionInfo[] = [
  { id: 'world', name: 'World', blurb: 'Borders, journeys and news from every continent.' },
  { id: 'us', name: 'U.S.', blurb: 'Cities, states and the people shaping them.' },
  { id: 'politics', name: 'Politics', blurb: 'Power, elections and the people who hold it.' },
  { id: 'business', name: 'Business', blurb: 'Money, work and the companies changing both.' },
  { id: 'tech', name: 'Tech', blurb: 'The machines we build, and what they do back.' },
  { id: 'ai', name: 'AI', blurb: 'Artificial intelligence — the models, the makers and what comes next.' },
  { id: 'science', name: 'Science', blurb: 'Discoveries, measured carefully.' },
  { id: 'health', name: 'Health', blurb: 'Medicine, bodies and how we stay well.' },
  { id: 'sports', name: 'Sports', blurb: 'Games, players and the scores that matter.' },
  { id: 'culture', name: 'Culture', blurb: 'Books, buildings, museums and how we spend our time.' },
  { id: 'opinion', name: 'Opinion', blurb: 'Arguments worth having.' },
]

export const SECTION_IDS = SECTIONS.map((s) => s.id)
export const sectionById: Record<string, SectionInfo> = Object.fromEntries(SECTIONS.map((s) => [s.id, s]))

/*
 * War / conflict topics. These are topic pages, not sections: an
 * article keeps its section and gains a topic when the classifier
 * finds both sides of the conflict named in it. A topic with no
 * matching articles stays visible with an honest empty state — no
 * empty page is hidden from the menu.
 * Labels are the owner's own words. ``slug`` is the plain topic
 * URL (``/topic/<slug>/``), mirroring backend
 * ``sitegen/build.py`` TOPIC_PAGES — the router links to the real
 * static topic page, not a hash anchor.
 */
export interface TopicInfo {
  id: string
  slug: string
  name: string
  blurb: string
}

export const TOPICS: TopicInfo[] = [
  { id: 'iran-us', slug: 'iran-vs-america', name: 'Iran vs America', blurb: 'Tensions and talks between Iran and the United States.' },
  { id: 'iran-israel', slug: 'iran-israel', name: 'Iran vs Israel', blurb: 'The conflict between Iran and Israel.' },
  { id: 'ukraine-russia', slug: 'ukraine-vs-russia', name: 'Ukraine vs Russia', blurb: 'The war in Ukraine.' },
  { id: 'israel-gaza', slug: 'israel-vs-gaza', name: 'Israel vs Gaza', blurb: 'The war in Gaza.' },
  { id: 'sudan-rsf', slug: 'sudan-vs-rsf', name: 'Sudan vs RSF', blurb: 'The war in Sudan between the Sudanese army and the RSF.' },
  { id: 'myanmar-rebels', slug: 'myanmar-vs-rebels', name: 'Myanmar vs Rebels', blurb: 'The conflict in Myanmar between the military and rebel forces.' },
  { id: 'yemen-houthis', slug: 'yemen-vs-houthis', name: 'Yemen vs Houthis', blurb: 'The conflict in Yemen with the Houthis.' },
  { id: 'syria-rebels', slug: 'syria-vs-rebels', name: 'Syria vs Rebels', blurb: 'The civil war in Syria.' },
]

export const TOPIC_IDS = TOPICS.map((t) => t.id)
export const topicById: Record<string, TopicInfo> = Object.fromEntries(TOPICS.map((t) => [t.id, t]))

/*
 * Homepage section blocks (owner order 2026-11-30): the homepage
 * carries major news only, in blocks for Politics, U.S. and War
 * first, then World, Business, Tech, Sports, Science, Health and
 * Culture. A block shows the freshest major stories in its section
 * (or, for War, in any of the war topics) that are not already on
 * the page above it. A block with no major stories stays hidden —
 * never an empty block.
 * Opinion is not a news block (it has its own band below).
 */
export interface HomepageBlock {
  id: string
  name: string
  kind: 'section' | 'war'
  topics?: string[]
}

export const HOMEPAGE_BLOCKS: HomepageBlock[] = [
  { id: 'politics', name: 'Politics', kind: 'section' },
  { id: 'us', name: 'U.S.', kind: 'section' },
  { id: 'war', name: 'War', kind: 'war', topics: TOPIC_IDS },
  { id: 'world', name: 'World', kind: 'section' },
  { id: 'business', name: 'Business', kind: 'section' },
  { id: 'tech', name: 'Tech', kind: 'section' },
  { id: 'ai', name: 'AI', kind: 'section' },
  { id: 'sports', name: 'Sports', kind: 'section' },
  { id: 'science', name: 'Science', kind: 'section' },
  { id: 'health', name: 'Health', kind: 'section' },
  { id: 'culture', name: 'Culture', kind: 'section' },
]
