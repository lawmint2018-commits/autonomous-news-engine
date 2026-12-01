// Format helpers for the new "Wire" theme.
//
// Adapted from the live frontend's format.js to the DESIGN.md §9.1
// contract: ago() returns mono uppercase ("12 MIN AGO", minimum
// "1 MIN AGO", never "just now"), clock() is 24-hour reader-local
// ("10:52"), longDate() is "1 DECEMBER 2026", and dupKey() is the
// 5-word near-duplicate key (§5). Everything else is unchanged.

export function ago(date, now = Date.now()) {
  const mins = Math.max(1, Math.round((now - date.getTime()) / 60_000));
  if (mins < 60) return `${mins} MIN AGO`;
  const hours = Math.round(mins / 60);
  if (hours < 24) return hours === 1 ? '1 HOUR AGO' : `${hours} HOURS AGO`;
  const days = Math.round(hours / 24);
  if (days === 1) return 'YESTERDAY';
  return `${days} DAYS AGO`;
}

export function clock(date) {
  return date.toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit', hour12: false });
}

export function longDate(date = new Date()) {
  const months = [
    'JANUARY', 'FEBRUARY', 'MARCH', 'APRIL', 'MAY', 'JUNE',
    'JULY', 'AUGUST', 'SEPTEMBER', 'OCTOBER', 'NOVEMBER', 'DECEMBER',
  ];
  return `${date.getDate()} ${months[date.getMonth()]} ${date.getFullYear()}`;
}

// Short date for the brand-bar clock, e.g. "TUE 1 DEC 2026".
export function shortDate(date = new Date()) {
  const days = ['SUN', 'MON', 'TUE', 'WED', 'THU', 'FRI', 'SAT'];
  const months = ['JAN', 'FEB', 'MAR', 'APR', 'MAY', 'JUN', 'JUL', 'AUG', 'SEP', 'OCT', 'NOV', 'DEC'];
  return `${days[date.getDay()]} ${date.getDate()} ${months[date.getMonth()]} ${date.getFullYear()}`;
}

export function compact(n) {
  return new Intl.NumberFormat('en', { notation: 'compact', maximumFractionDigits: 1 }).format(n);
}

export function initials(name) {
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

// Near-duplicate key (§5): first five words of the normalised title,
// after stripping apostrophes, a short leading "Source:"-style label
// of ≤4 words before a colon, and non-alphanumerics.
export function dupKey(title) {
  let t = (title || '').toLowerCase().replace(/['’]/g, '');
  const colon = t.indexOf(':');
  if (colon > 0 && colon <= 24) {
    const head = t.slice(0, colon).trim();
    if (head.split(' ').filter(Boolean).length <= 4) t = t.slice(colon + 1);
  }
  return t
    .replace(/[^a-z0-9 ]+/g, ' ')
    .split(' ')
    .filter(Boolean)
    .slice(0, 5)
    .join(' ');
}
