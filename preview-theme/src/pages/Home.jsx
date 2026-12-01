import { useEffect, useMemo } from 'react';
import { dupKey } from '../lib/format.js';
import { useNow } from '../lib/useNow.js';
import { SECTIONS, TOPICS } from '../data/sections.js';
import LeadStory from '../components/LeadStory.jsx';
import LiveWire from '../components/LiveWire.jsx';
import WireRiver from '../components/WireRiver.jsx';
import SectionIndex from '../components/SectionIndex.jsx';
import ConflictsBand from '../components/ConflictsBand.jsx';

// Fresh window (§5): published 1 minute to 5 hours ago.
const FRESH_MIN_MS = 60 * 1000;
const FRESH_MAX_MS = 5 * 60 * 60 * 1000;

// Section order for the index (§5.4).
const INDEX_ORDER = ['politics', 'us', 'world', 'business', 'tech', 'sports', 'science', 'health', 'culture', 'opinion'];

function isFresh(s, now) {
  const age = now - s.published.getTime();
  return age >= FRESH_MIN_MS && age <= FRESH_MAX_MS;
}

// Compute the front page in order — lead → river → section index →
// conflicts — sharing one exclusion set so no story appears twice
// and no event appears twice (near-duplicate suppression, §5).
function useFrontPage(data, now) {
  return useMemo(() => {
    const major = data.latest.filter((s) => s.major !== false);
    const lead = major[0] || null;
    const used = new Set(lead ? [lead.id] : []);
    const usedKeys = new Set(lead ? [dupKey(lead.title)] : []);
    const take = (list, n) => {
      const out = [];
      for (const s of list) {
        if (out.length >= n) break;
        if (used.has(s.id)) continue;
        const k = dupKey(s.title);
        if (usedKeys.has(k)) continue;
        used.add(s.id);
        usedKeys.add(k);
        out.push(s);
      }
      return out;
    };
    // River: ALL fresh major stories (deduped), minus the lead.
    const river = [];
    for (const s of major) {
      if (used.has(s.id)) continue;
      const k = dupKey(s.title);
      if (usedKeys.has(k)) continue;
      if (!isFresh(s, now)) continue;
      used.add(s.id);
      usedKeys.add(k);
      river.push(s);
    }
    // Section index: freshest 3 major per section from what remains.
    const blocks = INDEX_ORDER.map((id) => {
      const section = SECTIONS.find((s) => s.id === id);
      const pool = major.filter((s) => s.section === id);
      return { section, stories: take(pool, 3) };
    }).filter((b) => b.stories.length > 0);
    // Conflicts band: freshest 3 major per war topic from what remains.
    const conflicts = TOPICS.map((topic) => {
      const pool = major.filter((s) => (s.topics || []).includes(topic.id));
      return { topic, stories: take(pool, 3) };
    }).filter((t) => t.stories.length > 0);
    // Chips: sections present in the fresh river set.
    const freshSectionIds = new Set(river.map((s) => s.section));
    const chipSections = SECTIONS.filter((s) => freshSectionIds.has(s.id));
    return { lead, river, blocks, conflicts, chipSections };
  }, [data, now]);
}

export default function Home({ data, query, onClearQuery }) {
  const now = useNow();
  const { lead, river, blocks, conflicts, chipSections } = useFrontPage(data, now);

  useEffect(() => {
    document.title = "USNews7 — America's news, around the clock";
  }, []);

  if (!lead) {
    return (
      <div className="content-narrow">
        <p className="empty-label">NOTHING HERE YET</p>
        <p>No stories have been published yet. Fresh stories will appear here as soon as they are published.</p>
      </div>
    );
  }

  return (
    <div className="home">
      <LeadStory story={lead} now={now} />
      {(data.live || []).length > 0 && <LiveWire live={data.live} />}
      <WireRiver
        stories={river}
        sections={chipSections}
        query={query}
        onClearQuery={onClearQuery}
        now={now}
      />
      <SectionIndex blocks={blocks} />
      <ConflictsBand topics={conflicts} />
    </div>
  );
}
