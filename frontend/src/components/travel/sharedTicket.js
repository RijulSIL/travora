/**
 * One ticket for several legs (backend app/services/shared_ticket.py). An airline or agent often
 * issues one ticket for a round trip or a multi-leg journey: whoever uploads it picks the file once
 * and ticks the other legs it covers. Each leg keeps its own share of the fare, so the fare is
 * counted once: the fare printed for each journey when the ticket shows one, otherwise the whole
 * fare on the leg it's uploaded on and ₹0 on the others (movable before saving).
 *
 * An upload form's fields carry `also`: { [seq]: fare text } for each other leg ticked.
 */

const asNumber = (v) => {
  const n = Number(String(v ?? '').replace(/,/g, '').trim());
  return Number.isFinite(n) ? n : NaN;
};

/** The other legs the ticket was read to cover, as the form's `also`: only legs the uploader can
 * still put it on (`otherLegs`), with the fare read for each ('' when none was). */
export function alsoFromRead(alsoLegs, otherLegs) {
  const allowed = new Set((otherLegs || []).map((s) => s.seq));
  const out = {};
  for (const leg of alsoLegs || []) {
    if (allowed.has(leg.seq)) out[leg.seq] = leg.amount || '';
  }
  return out;
}

/** The ticked other legs, in leg order. */
export function alsoSeqs(fields) {
  return Object.keys(fields?.also || {})
    .map(Number)
    .sort((a, b) => a - b);
}

/** The whole ticket's fare: this leg's plus every ticked leg's. */
export function ticketTotal(fields) {
  const parts = [fields?.ticket_amount, ...alsoSeqs(fields).map((seq) => fields.also[seq])];
  return parts.reduce((sum, v) => sum + (asNumber(v) > 0 ? asNumber(v) : 0), 0);
}

/**
 * What's wrong with the fare(s), as "Add … to save" words, or null. One leg: more than ₹0. Several
 * legs on the ticket: each ₹0 or more (one may carry the whole fare) and the ticket more than ₹0.
 */
export function fareProblem(fields) {
  const seqs = alsoSeqs(fields);
  if (!seqs.length) return asNumber(fields?.ticket_amount) > 0 ? null : 'the ticket amount';
  const values = [fields.ticket_amount, ...seqs.map((seq) => fields.also[seq])];
  if (values.some((v) => String(v ?? '').trim() === '' || !(asNumber(v) >= 0))) return 'a fare for each leg (0 is fine)';
  return ticketTotal(fields) > 0 ? null : 'the ticket’s fare';
}

/** Adds the other legs to an upload's form data (the server's `also_legs`). */
export function appendAlsoLegs(fd, fields) {
  const seqs = alsoSeqs(fields);
  if (seqs.length) {
    fd.append('also_legs', JSON.stringify(seqs.map((seq) => ({ seq, ticket_amount: String(fields.also[seq] ?? '') }))));
  }
}

/**
 * For each ticketed leg, the other legs on the same ticket (same file), in leg order; legs on a
 * ticket of their own aren't in the map. `segments`: [{seq, ticket: {file_sha256}}].
 */
export function sameTicketPeers(segments) {
  const byFile = new Map();
  for (const s of segments || []) {
    const digest = s?.ticket?.file_sha256;
    if (!digest) continue;
    if (!byFile.has(digest)) byFile.set(digest, []);
    byFile.get(digest).push(s);
  }
  const out = new Map();
  for (const group of byFile.values()) {
    if (group.length < 2) continue;
    for (const s of group) out.set(s.seq, group.filter((o) => o.seq !== s.seq));
  }
  return out;
}
