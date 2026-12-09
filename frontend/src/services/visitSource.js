/**
 * Where this visit came from: the `source` in the address it was opened with, e.g. Simon Connect
 * links to https://travora.simonindia.ai/?source=simonconnect. Read once when the app loads (and
 * again if a later address has one) and remembered for the rest of the visit in this tab (session
 * storage), so it survives the trip to Microsoft and back. Sign out forgets it.
 *
 * Only a visit from Simon Connect signs a signed-out person in with Microsoft by itself; anyone else
 * gets the landing page at `/`, or the sign-in page for a link to a page inside Travora.
 */

const KEY = 'visit_source';
const AUTO_SIGN_IN_SOURCES = new Set(['simonconnect']);

/** Remember the address's `source`, if it has one. */
export function rememberVisitSource() {
  try {
    const source = new URLSearchParams(window.location.search).get('source');
    if (source) sessionStorage.setItem(KEY, source.trim().toLowerCase().slice(0, 50));
  } catch {
    /* storage unavailable: treated as a visit from nowhere in particular */
  }
}

/** This visit's source ('simonconnect', ...), or null. */
export function visitSource() {
  try {
    return sessionStorage.getItem(KEY);
  } catch {
    return null;
  }
}

export function forgetVisitSource() {
  try {
    sessionStorage.removeItem(KEY);
  } catch {
    /* nothing remembered */
  }
}

/** Whether this visit may sign the person in with Microsoft by itself (it came from Simon Connect). */
export function autoSignInAllowed() {
  return AUTO_SIGN_IN_SOURCES.has(visitSource());
}
