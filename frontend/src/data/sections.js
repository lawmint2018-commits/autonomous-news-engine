/*
 * Sections and war/conflict topics, in BBC News menu order (World,
 * U.S., Politics, Business, Tech, Science, Health, Sports, Culture,
 * Opinion — BBC puts World before its home nation; we do the same).
 * The engine files every published article into one of these sections
 * (backend/app/services/classifier.py); the frontend never invents a
 * section. A section with no stories stays out of the navigation
 * until the engine publishes into it (see Masthead / Section.jsx).
 */
export const SECTIONS = [
  { id: 'world', name: 'World', blurb: 'Borders, journeys and news from every continent.' },
  { id: 'us', name: 'U.S.', blurb: 'Cities, states and the people shaping them.' },
  { id: 'politics', name: 'Politics', blurb: 'Power, elections and the people who hold it.' },
  { id: 'business', name: 'Business', blurb: 'Money, work and the companies changing both.' },
  { id: 'tech', name: 'Tech', blurb: 'The machines we build, and what they do back.' },
  { id: 'science', name: 'Science', blurb: 'Discoveries, measured carefully.' },
  { id: 'health', name: 'Health', blurb: 'Medicine, bodies and how we stay well.' },
  { id: 'sports', name: 'Sports', blurb: 'Games, players and the scores that matter.' },
  { id: 'culture', name: 'Culture', blurb: 'Books, buildings, museums and how we spend our time.' },
  { id: 'opinion', name: 'Opinion', blurb: 'Arguments worth having.' },
];

export const SECTION_IDS = SECTIONS.map((s) => s.id);
export const sectionById = Object.fromEntries(SECTIONS.map((s) => [s.id, s]));

/*
 * War / conflict topics. These are topic pages, not sections: an
 * article keeps its section and gains a topic when the classifier
 * finds both sides of the conflict named in it. A topic with no
 * matching articles stays hidden until articles exist — no empty
 * pages. Labels are the owner's own words.
 */
export const TOPICS = [
  { id: 'iran-us', name: 'Iran vs America', blurb: 'Tensions and talks between Iran and the United States.' },
  { id: 'iran-israel', name: 'Iran vs Israel', blurb: 'The conflict between Iran and Israel.' },
  { id: 'ukraine-russia', name: 'Ukraine vs Russia', blurb: 'The war in Ukraine.' },
];

export const TOPIC_IDS = TOPICS.map((t) => t.id);
export const topicById = Object.fromEntries(TOPICS.map((t) => [t.id, t]));
