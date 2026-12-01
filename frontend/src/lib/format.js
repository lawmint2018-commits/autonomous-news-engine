const rtf = new Intl.RelativeTimeFormat('en', { numeric: 'auto', style: 'short' });

export function ago(date, now = Date.now()) {
  const mins = Math.round((now - date.getTime()) / 60_000);
  if (mins < 1) return 'Just now';
  if (mins < 60) return `${mins} min ago`;
  const hours = Math.round(mins / 60);
  if (hours < 24) return `${hours} hr ago`;
  return rtf.format(-Math.round(hours / 24), 'day');
}

export function clock(date) {
  return date.toLocaleTimeString('en-US', { hour: 'numeric', minute: '2-digit' });
}

export function longDate(date = new Date()) {
  return date.toLocaleDateString('en-US', { weekday: 'long', day: 'numeric', month: 'long', year: 'numeric' });
}

export function compact(n) {
  return new Intl.NumberFormat('en', { notation: 'compact', maximumFractionDigits: 1 }).format(n);
}

export function initials(name) {
  // A brand-style first word (e.g. "USNews7") supplies both initials:
  // "USNews7 Newsroom" -> "US", not "UN". Normal names are unchanged
  // ("John Smith" -> "JS").
  const first = (name || '').split(' ')[0] || '';
  if (/^[A-Z]{2}/.test(first)) return first.slice(0, 2);
  return name
    .split(' ')
    .map((p) => p[0])
    .slice(0, 2)
    .join('');
}

export function plainText(story) {
  return [story.title, story.dek, ...story.body.map((b) => (typeof b === 'string' ? b : b.text))].join('\n\n');
}
