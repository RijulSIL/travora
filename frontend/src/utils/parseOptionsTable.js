/**
 * Reads a pasted table of flight/train options into option rows for the booking conversation
 * (components/agentChat). Agents copy the table their booking system or email already has —
 * Sr No | Flight No | From | Dep Date-Time | To | Arrival Date-Time | Fare Type | Duration | Class | Fare
 * — from Outlook, Excel or a web page. The clipboard then holds it as HTML (a <table>) and/or as
 * tab-separated text; both are read. Columns are matched by their headings; with no heading row,
 * that usual order is assumed.
 *
 * Each row comes back as { name, number, from_station, depart_date (YYYY-MM-DD), depart_time
 * (HH:MM), to_station, arrive_date, arrive_time, fare_type, duration (HH:MM), travel_class,
 * fare_inr } with '' for anything missing — the same fields the server takes.
 */

const MONTHS = { jan: 1, feb: 2, mar: 3, apr: 4, may: 5, jun: 6, jul: 7, aug: 8, sep: 9, oct: 10, nov: 11, dec: 12 };
const ENTITIES = { nbsp: ' ', amp: '&', lt: '<', gt: '>', quot: '"', apos: "'", ndash: '–', mdash: '—', rsquo: '’', lsquo: '‘' };
const pad2 = (n) => String(n).padStart(2, '0');

export const cleanCell = (value) =>
  String(value ?? '')
    .replace(/\u00a0/g, ' ')
    .replace(/\s+/g, ' ')
    .trim();

function decodeEntities(text) {
  return text
    .replace(/&#(\d+);/g, (_, n) => String.fromCharCode(Number(n)))
    .replace(/&#x([0-9a-f]+);/gi, (_, n) => String.fromCharCode(parseInt(n, 16)))
    .replace(/&([a-z]+);/gi, (m, name) => ENTITIES[name.toLowerCase()] ?? m);
}

/** Rows of cell texts from pasted HTML (Outlook, Excel, a web page). */
export function rowsFromHtml(html) {
  const body = String(html || '')
    .replace(/<!--[\s\S]*?-->/g, '')
    .replace(/<(style|script)[\s\S]*?<\/\1>/gi, '');
  const rows = [];
  for (const [tr] of body.matchAll(/<tr[\s>][\s\S]*?<\/tr>/gi)) {
    // The whole opening tag goes, attributes and all: email tables put valign="top" data-ogsb="…"
    // and the like on every cell (a quoted value may even hold a ">").
    const cells = [...tr.matchAll(/<t[dh](?:\s(?:[^>"']|"[^"]*"|'[^']*')*)?>([\s\S]*?)<\/t[dh]>/gi)].map(([, inner]) =>
      cleanCell(decodeEntities(inner.replace(/<\/(p|div|li)>|<br\s*\/?>/gi, ' ').replace(/<[^>]+>/g, ''))),
    );
    if (cells.length) rows.push(cells);
  }
  return rows;
}

/** Rows of cell texts from tab-separated text (Excel, or a table copied as plain text). */
export function rowsFromText(text) {
  return String(text || '')
    .split(/\r?\n/)
    .filter((line) => line.trim())
    .map((line) => line.split('\t').map(cleanCell));
}

// A heading cell -> which field it holds. Checked in this order ("Fare Type" before "Fare",
// "Total"/"To" kept apart).
const HEADINGS = [
  ['sr', (h) => /^(sr|s\.?\s?no|sl|#|no\.?)\b/.test(h) && !/flight|train/.test(h)],
  ['fare_type', (h) => /fare\s*(type|basis|family|brand)|^type$/.test(h)],
  ['flight', (h) => /flight|train|carrier|airline/.test(h)],
  ['depart', (h) => /^dep|departure/.test(h)],
  ['arrive', (h) => /^arr|arrival/.test(h)],
  ['duration', (h) => /dur|journey time|travel time/.test(h)],
  ['class', (h) => /class|cabin/.test(h)],
  ['fare', (h) => /fare|price|amount|total|cost|rate/.test(h)],
  ['from', (h) => /^(from|origin|source)\b/.test(h)],
  ['to', (h) => /^(to|destination)\b/.test(h)],
];
// The column order agents use when the heading row wasn't copied.
const USUAL_ORDER = ['sr', 'flight', 'from', 'depart', 'to', 'arrive', 'fare_type', 'duration', 'class', 'fare'];

function headingColumns(cells) {
  const columns = cells.map((cell) => {
    const h = cell.toLowerCase();
    return HEADINGS.find(([, test]) => test(h))?.[0] || null;
  });
  const known = columns.filter(Boolean);
  // A heading row names several columns and holds no times or fares.
  return known.length >= 3 && new Set(known).size === known.length && !cells.some((c) => /\d{1,2}:\d{2}|\d{3,}/.test(c))
    ? columns
    : null;
}

/** 'Air India-2499' / 'Air India Express-1263' / 'IndiGo 6E 2134' / 'AI 2499' -> {name, number}. */
export function parseFlightNo(text) {
  const t = cleanCell(text);
  const m = /^(.*?)(?:^|[\s-]+)((?:[A-Z0-9]{2}[\s-]*)?\d{1,5})$/.exec(t);
  if (!m) return { name: t, number: '' };
  return { name: cleanCell(m[1].replace(/[-–]+$/, '')), number: cleanCell(m[2]) };
}

/**
 * 'Dec 02 2026-05:25', '02 Dec 2026 05:25', '02/12/2026 05:25' (day first), '2026-12-02 05:25',
 * '05:25' -> {date: 'YYYY-MM-DD' | '', time: 'HH:MM' | ''}. A date without a year takes `year`.
 */
export function parseDateTime(text, year) {
  const t = cleanCell(text);
  let time = '';
  const clock = /(\d{1,2})[:.](\d{2})(?!\d)\s*(am|pm)?/i.exec(t.replace(/^\d{4}-\d{1,2}-\d{1,2}/, ''));
  if (clock) {
    let h = Number(clock[1]);
    const ampm = (clock[3] || '').toLowerCase();
    if (ampm === 'pm' && h < 12) h += 12;
    if (ampm === 'am' && h === 12) h = 0;
    if (h < 24 && Number(clock[2]) < 60) time = `${pad2(h)}:${clock[2]}`;
  }
  let y;
  let mo;
  let d;
  let m = /(\d{4})-(\d{1,2})-(\d{1,2})/.exec(t);
  if (m) [, y, mo, d] = m.map(Number);
  if (!m) {
    m = /\b([A-Za-z]{3,9})\.?\s*(\d{1,2})(?:st|nd|rd|th)?,?\s*(\d{4})?/.exec(t);
    if (m && MONTHS[m[1].slice(0, 3).toLowerCase()]) {
      [mo, d, y] = [MONTHS[m[1].slice(0, 3).toLowerCase()], Number(m[2]), Number(m[3] || year)];
    } else m = null;
  }
  if (!m) {
    m = /\b(\d{1,2})(?:st|nd|rd|th)?[\s-]*([A-Za-z]{3,9})\.?[\s-]*(\d{4})?/.exec(t);
    if (m && MONTHS[m[2].slice(0, 3).toLowerCase()]) {
      [d, mo, y] = [Number(m[1]), MONTHS[m[2].slice(0, 3).toLowerCase()], Number(m[3] || year)];
    } else m = null;
  }
  if (!m) {
    m = /\b(\d{1,2})[/.](\d{1,2})[/.](\d{2,4})\b/.exec(t);
    if (m) [d, mo, y] = [Number(m[1]), Number(m[2]), Number(m[3].length === 2 ? `20${m[3]}` : m[3])];
  }
  const valid = m && y && mo >= 1 && mo <= 12 && d >= 1 && d <= 31;
  return { date: valid ? `${y}-${pad2(mo)}-${pad2(d)}` : '', time };
}

/** '01:15', '1h 15m', '1 hr 15 min', '75 min' -> 'HH:MM' ('' when unreadable). */
export function parseDuration(text) {
  const t = cleanCell(text).toLowerCase();
  let m = /^(\d{1,2}):(\d{2})$/.exec(t);
  if (m) return `${pad2(m[1])}:${m[2]}`;
  m = /(?:(\d{1,2})\s*h\w*)?\s*(?:(\d{1,3})\s*m\w*)?/.exec(t);
  if (m && (m[1] || m[2])) {
    const minutes = Number(m[1] || 0) * 60 + Number(m[2] || 0);
    return `${pad2(Math.floor(minutes / 60))}:${pad2(minutes % 60)}`;
  }
  return '';
}

/** '10309.00', '₹ 10,309', 'INR 10309' -> '10309.00' style text ('' when there's no amount). */
export function parseFare(text) {
  const m = /\d[\d,]*(\.\d{1,2})?/.exec(cleanCell(text));
  return m ? m[0].replace(/,/g, '') : '';
}

/** 'Delhi (T3), India' -> 'Delhi (T3)'. */
const parseStation = (text) => cleanCell(text).replace(/,\s*india$/i, '');

/** Table rows (cell texts) -> option rows. `year`: for dates written without one. */
export function optionsFromRows(rows, { year = new Date().getFullYear() } = {}) {
  let columns = null;
  const options = [];
  for (const cells of rows) {
    if (cells.filter(Boolean).length < 3) continue; // a caption like "Outbound : Delhi – Lucknow"
    const heading = headingColumns(cells);
    if (heading) {
      columns = heading;
      continue;
    }
    const layout = columns || (cells.length >= 10 ? USUAL_ORDER : cells.length === 9 ? USUAL_ORDER.slice(1) : null);
    if (!layout) continue;
    const cell = (key) => {
      const i = layout.indexOf(key);
      return i >= 0 ? cells[i] || '' : '';
    };
    const { name, number } = parseFlightNo(cell('flight'));
    if (!name && !number) continue;
    const dep = parseDateTime(cell('depart'), year);
    const arr = parseDateTime(cell('arrive'), year);
    options.push({
      name,
      number,
      from_station: parseStation(cell('from')),
      depart_date: dep.date,
      depart_time: dep.time,
      to_station: parseStation(cell('to')),
      arrive_date: arr.date,
      arrive_time: arr.time,
      fare_type: cleanCell(cell('fare_type')),
      duration: parseDuration(cell('duration')),
      travel_class: cleanCell(cell('class')),
      fare_inr: parseFare(cell('fare')),
    });
  }
  return options;
}

/** What was pasted (HTML preferred, then tab-separated text) -> option rows. */
export function optionsFromClipboard({ html, text }, opts) {
  const fromHtml = html ? optionsFromRows(rowsFromHtml(html), opts) : [];
  return fromHtml.length ? fromHtml : optionsFromRows(rowsFromText(text), opts);
}
