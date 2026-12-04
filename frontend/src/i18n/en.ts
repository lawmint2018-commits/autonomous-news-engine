/*
 * English interface strings. English-only: the demo's 9-language packs,
 * loadPack/switchLang and the language pickers are gone (plan §8).
 * `t()` is a plain lookup with {{var}} interpolation and _one/_other
 * plurals for `count` — no i18next, no runtime language loading.
 */

const en = {
  skip: 'Skip to content',
  menu: 'Menu',
  closeMenu: 'Close menu',
  search: 'Search',
  searchPh: 'Search stories, people and places',
  searchTitle: 'Search stories',
  esc: 'Esc',
  saved: 'Saved',
  savedStories: 'Saved stories',
  live: 'Live',
  liveCoverage: 'Live coverage',
  liveUpdates: 'Live updates',
  followStory: 'Follow the story',
  readStory: 'Read the story',
  save: 'Save',
  savedState: 'Saved',
  saveStory: 'Save “{{title}}”',
  by: 'By {{name}}',
  minRead: '{{n}} min read',
  justNow: 'Just now',
  minAgo: '{{n}} min ago',
  hrAgo: '{{n}} hr ago',
  updated: 'Updated {{time}}',
  published: 'Published {{time}}',
  reportingBy: 'Reporting by {{name}}',
  followLive: 'Follow live coverage',
  topStories: 'Top stories',
  topSub: 'Selected by our editors',
  latest: 'Latest',
  latestSub: 'Every story, newest first',
  showMore: 'Show more',
  feature: 'Feature',
  readFeature: 'Read the feature',
  opinion: 'Opinion',
  allOpinion: 'All opinion',
  read: 'Read',
  yourNews: 'Your news',
  aboutUs: 'About USNews7',
  newsroom: 'Newsroom',
  contact: 'Contact',
  corrections: 'Corrections',
  privacy: 'Privacy',
  footerNote: 'Every story on USNews7 is written by the USNews7 newsroom.',
  photoCredit: 'Photos carry a credit line where one was supplied with the image.',
  goTo: 'Go to',
  tagline: 'Reporting on America and the world, around the clock. Seven stories to know, every morning.',
  copyright: '© 2026 USNews7.com.',
  backTop: 'Back to top',
  storyCount_one: '{{count}} story',
  storyCount_other: '{{count}} stories',
  latestAt: 'latest {{time}}',
  allSection: 'All {{name}} stories',
  readNext: 'Read next',
  inThisStory: 'In this story',
  moreIn: 'More in {{name}}',
  keyPoints: 'Key points',
  storyTools: 'Story tools',
  share: 'Share',
  textSize: 'Text size',
  textSizeIs: 'Text size: {{size}}',
  size_s: 'Small',
  size_m: 'Medium',
  size_l: 'Large',
  linkCopied: 'Link copied.',
  copyFail: 'Couldn’t copy. Copy the address from your browser instead.',
  savedToast: 'Saved. Find it under Saved stories.',
  removedToast: 'Removed from saved stories.',
  audioNA: 'Audio isn’t available in this browser.',
  notFound: 'Story not found',
  notFoundText: 'This story isn’t available. It may have moved, or the link may be incomplete.',
  goFront: 'Go to the front page',
  savedDesc_one: '{{count}} story, kept in this browser.',
  savedDesc_other: '{{count}} stories, kept in this browser.',
  savedEmptyDesc: 'Stories you save are kept here, in this browser.',
  savedEmpty: 'Nothing saved yet. Use the bookmark on any story to keep it here for later.',
  startWith: 'Start with Today’s 7',
  remove: 'Remove',
  results_one: '{{count}} story',
  results_other: '{{count}} stories',
  noResults: 'No stories match “{{q}}”. Try a place, a person or a section name.',
  breadcrumb: 'Breadcrumb',
  otherSections: 'Other sections',
  otherTopics: 'Other topics',
  warConflicts: 'War & Conflicts',
  noSectionStories: 'No {{name}} stories yet. Stories will appear here as soon as they are collected, checked and published.',
  briefIntro: 'USNews7 briefing for {{date}}.',
  briefNum: 'Number {{n}}.',
  briefOutro: 'That’s the briefing. Thanks for listening to USNews7.',
  saidBy: 'said {{by}}',
  frontPage: 'USNews7 front page',
  home: 'Home',
  sectionsNav: 'Sections',
  todaysA: 'Today’s',
  todaysB: '',
  todays7: 'Today’s 7',
  listen: 'Listen',
  listenLen: '3 min',
  listenBrief: 'Listen to Today’s 7, about three minutes',
  stop: 'Stop',
  stopBrief: 'Stop the briefing',
  pause: 'Pause the slideshow',
  play: 'Play the slideshow',
  prev: 'Previous story',
  next: 'Next story',
  upNext: 'Up next',
  storyOf: 'Story {{n}} of {{total}}',
  sevenList: 'The seven stories',
}

export default en
export type UIKey = keyof typeof en

const dict = en as Record<string, string>

/** Plain English lookup. `vars.count` selects the _one/_other plural form. */
export function t(key: string, vars?: Record<string, string | number>): string {
  let s: string | undefined
  const count = vars?.count
  if (typeof count === 'number') {
    s = dict[count === 1 ? `${key}_one` : `${key}_other`] ?? dict[key]
  } else {
    s = dict[key]
  }
  if (s === undefined) return key
  if (vars) {
    for (const [k, v] of Object.entries(vars)) s = s.replaceAll(`{{${k}}}`, String(v))
  }
  return s
}
