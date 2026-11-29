export const SECTIONS = [
  { id: 'us', name: 'U.S.', blurb: 'Cities, states and the people shaping them.' },
  { id: 'world', name: 'World', blurb: 'Borders, journeys and news from every continent.' },
  { id: 'business', name: 'Business', blurb: 'Money, work and the companies changing both.' },
  { id: 'tech', name: 'Tech', blurb: 'The machines we build, and what they do back.' },
  { id: 'science', name: 'Science', blurb: 'Discoveries, measured carefully.' },
  { id: 'culture', name: 'Culture', blurb: 'Books, buildings, museums and how we spend our time.' },
  { id: 'opinion', name: 'Opinion', blurb: 'Arguments worth having.' },
];

export const SECTION_IDS = SECTIONS.map((s) => s.id);
export const sectionById = Object.fromEntries(SECTIONS.map((s) => [s.id, s]));
