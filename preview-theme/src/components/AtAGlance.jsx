// "AT A GLANCE" box (§6.2): summary list, deduped against the dek
// and against itself. Renders nothing when empty.
export default function AtAGlance({ summary, dek }) {
  const items = [];
  const seen = new Set();
  const norm = (t) => (t || '').trim().toLowerCase();
  const dekN = norm(dek);
  for (const s of summary || []) {
    const t = (typeof s === 'string' ? s : s?.text || '').trim();
    if (!t) continue;
    const n = norm(t);
    if (n === dekN || seen.has(n)) continue;
    seen.add(n);
    items.push(t);
  }
  if (items.length === 0) return null;
  return (
    <aside className="at-a-glance" aria-label="At a glance">
      <p className="at-a-glance-title">AT A GLANCE</p>
      <ul>
        {items.map((t, i) => (
          <li key={i}>{t}</li>
        ))}
      </ul>
    </aside>
  );
}
