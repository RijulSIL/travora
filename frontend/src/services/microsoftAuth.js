import api from './api';
import { setSession } from '../store/authStore';

/**
 * Sign in with Microsoft (Entra ID), done by the browser: authorization code + PKCE against the
 * app registration's "Single-page application" platform (no client secret). Microsoft sends the
 * browser back to the site's own address (PublicIndex) with ?code&state; we swap the code for an
 * ID token and hand that to the backend (POST /auth/microsoft), which lets the person in only if
 * they already have a Travora account.
 *
 * Signed-out visitors are sent to Microsoft straight away (MicrosoftAutoSignIn), with no forced
 * prompt: someone already signed in to Microsoft (e.g. from Simon Connect) comes straight back
 * signed in, to the page they asked for.
 */

const PENDING_KEY = 'microsoft_sign_in';
// When this tab last went to Microsoft by itself (not from a button): a second automatic trip
// soon after means something keeps failing, so the error page is shown instead of looping.
const AUTO_KEY = 'microsoft_auto_sign_in_at';
const AUTO_LOOP_WINDOW_MS = 30 * 1000;
const SCOPE = 'openid profile email';
const AUTHORITY = 'https://login.microsoftonline.com';
const DEFAULT_RETURN = '/dashboard';
// Pages not worth coming back to after signing in.
const NO_RETURN = new Set(['/', '/login', '/signed-out', '/sign-in-error', '/forgot-password', '/reset-password']);

/** Where to go after signing in: a path on this site (with its query), else Home. */
export function safeReturnTo(value) {
  if (typeof value !== 'string' || !value.startsWith('/') || value.startsWith('//') || value.startsWith('/\\')) {
    return DEFAULT_RETURN;
  }
  return NO_RETURN.has(value.split(/[?#]/)[0]) ? DEFAULT_RETURN : value;
}

/** Whether this tab went to Microsoft by itself a moment ago (see AUTO_KEY). */
export function autoSignInTriedRecently() {
  const at = Number(sessionStorage.getItem(AUTO_KEY) || 0);
  return Boolean(at) && Date.now() - at < AUTO_LOOP_WINDOW_MS;
}

let optionsPromise = null;

/** What the login page shows (GET /auth/login-options): { microsoft: {tenant_id, client_id} | null, password_login }. */
export function getLoginOptions() {
  if (!optionsPromise) {
    optionsPromise = api
      .get('/auth/login-options')
      .then((response) => response.data)
      .catch((err) => {
        optionsPromise = null;
        throw err;
      });
  }
  return optionsPromise;
}

function base64url(bytes) {
  let text = '';
  bytes.forEach((b) => {
    text += String.fromCharCode(b);
  });
  return btoa(text).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
}

function randomString(byteCount) {
  const bytes = new Uint8Array(byteCount);
  crypto.getRandomValues(bytes);
  return base64url(bytes);
}

// Must be exactly a redirect URI registered in Azure (Single-page application): the site's address.
function redirectUri() {
  return window.location.origin;
}

/**
 * Send the browser to Microsoft's sign-in page (a normal redirect). No prompt is forced, so an
 * existing Microsoft sign-in is used without asking anything. `returnTo`: the page to open after
 * signing in. `chooseAccount`: ask which account (the "Use a different account" link only).
 * `automatic`: not from a button (counted by the loop guard).
 */
export async function startMicrosoftSignIn(
  { tenant_id: tenantId, client_id: clientId, domain_hint: domainHint },
  { returnTo = DEFAULT_RETURN, chooseAccount = false, automatic = false } = {},
) {
  if (!window.crypto?.subtle) {
    throw new Error('Sign in with Microsoft needs the site to be opened over https.');
  }
  const verifier = randomString(32);
  const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(verifier));
  const state = randomString(16);
  const nonce = randomString(16);
  sessionStorage.setItem(
    PENDING_KEY,
    JSON.stringify({
      state,
      nonce,
      verifier,
      tenantId,
      clientId,
      redirectUri: redirectUri(),
      returnTo: safeReturnTo(returnTo),
    }),
  );
  if (automatic) sessionStorage.setItem(AUTO_KEY, String(Date.now()));
  const params = new URLSearchParams({
    client_id: clientId,
    response_type: 'code',
    response_mode: 'query',
    redirect_uri: redirectUri(),
    scope: SCOPE,
    state,
    nonce,
    code_challenge: base64url(new Uint8Array(digest)),
    code_challenge_method: 'S256',
  });
  if (domainHint) params.set('domain_hint', domainHint);
  if (chooseAccount) params.set('prompt', 'select_account');
  window.location.assign(`${AUTHORITY}/${encodeURIComponent(tenantId)}/oauth2/v2.0/authorize?${params}`);
}

/** Microsoft's answer, when this page load is the end of a sign-in (?state with ?code or ?error). */
export function microsoftCallbackParams() {
  const params = new URLSearchParams(window.location.search);
  if (!params.get('state') || !(params.get('code') || params.get('error'))) return null;
  return params;
}

function microsoftErrorText(code, description) {
  const text = String(description || '');
  if (text.includes('AADSTS50105')) {
    return "Your Microsoft account hasn't been given access to Travora. Ask your IT admin.";
  }
  if (code === 'access_denied' || text.includes('AADSTS65004')) return 'Microsoft sign-in was cancelled.';
  if (code === 'consent_required' || text.includes('AADSTS65001') || text.includes('AADSTS90094')) {
    return 'Travora needs an admin to approve its sign-in permissions in Microsoft. Ask your IT admin.';
  }
  // "AADSTS700054: ... Trace ID: ..." — keep the readable part.
  const readable = text.split(/\r?\n|Trace ID:/)[0].trim();
  return readable || 'Microsoft sign-in failed. Please try again.';
}

async function finishSignIn(params) {
  let pending = null;
  try {
    pending = JSON.parse(sessionStorage.getItem(PENDING_KEY) || 'null');
  } catch {
    pending = null;
  }
  sessionStorage.removeItem(PENDING_KEY);
  // A reload of this address mustn't try the same (now used) code again.
  window.history.replaceState(null, '', window.location.pathname);

  const fail = (message) => {
    const err = new Error(message);
    err.returnTo = safeReturnTo(pending?.returnTo);
    return err;
  };

  if (!pending || params.get('state') !== pending.state) {
    throw fail('That sign-in has expired or was started in another tab. Please try again.');
  }
  if (params.get('error')) {
    throw fail(microsoftErrorText(params.get('error'), params.get('error_description')));
  }

  let tokens;
  try {
    const response = await fetch(`${AUTHORITY}/${encodeURIComponent(pending.tenantId)}/oauth2/v2.0/token`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
      body: new URLSearchParams({
        client_id: pending.clientId,
        grant_type: 'authorization_code',
        code: params.get('code'),
        redirect_uri: pending.redirectUri,
        code_verifier: pending.verifier,
        scope: SCOPE,
      }),
    });
    tokens = await response.json();
    if (!response.ok || !tokens.id_token) {
      throw new Error(microsoftErrorText(tokens.error, tokens.error_description));
    }
  } catch (err) {
    throw fail(err?.message || "Couldn't reach Microsoft. Please try again.");
  }

  try {
    const { data } = await api.post('/auth/microsoft', { id_token: tokens.id_token, nonce: pending.nonce });
    setSession(data);
    return { session: data, returnTo: safeReturnTo(pending.returnTo) };
  } catch (err) {
    throw fail(err.response?.data?.detail || err.message || 'Sign in failed');
  }
}

let completion = null;

/** Finish the sign-in Microsoft sent the browser back from — once per page load (React runs
 * effects twice in development, and a code can only be used once). Resolves with
 * { session, returnTo }; a failure carries .returnTo too, for the error page's "Try again". */
export function completeMicrosoftSignIn(params) {
  if (!completion) completion = finishSignIn(params);
  return completion;
}
