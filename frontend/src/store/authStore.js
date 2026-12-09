import { create } from 'zustand';

import { forgetVisitSource } from '../services/visitSource';
import { selectResolvedRole } from './authSelectors';

export { DEFAULT_RESOLVED_ROLE, selectResolvedRole } from './authSelectors';

export const useAuthStore = create((set) => ({
  accessToken: null,
  refreshToken: typeof localStorage !== 'undefined' ? localStorage.getItem('refresh_token') : null,
  user: null,
  profile: null,
  isAuthenticated: false,
  setProfile: (profile) => set({ profile }),
  setSession: ({ accessToken, access_token, refresh_token, user }) => {
    const rt = refresh_token || useAuthStore.getState().refreshToken;
    if (refresh_token && typeof localStorage !== 'undefined') {
      localStorage.setItem('refresh_token', refresh_token);
    }
    set({
      accessToken: accessToken || access_token, 
      refreshToken: rt,
      user, 
      isAuthenticated: true 
    });
  },
  clearSession: () => {
    if (typeof localStorage !== 'undefined') {
      localStorage.removeItem('refresh_token');
    }
    set({
      accessToken: null,
      refreshToken: null,
      user: null,
      profile: null,
      isAuthenticated: false,
    });
  },
}));


// Another tab swapped the refresh token (each refresh cancels the old one) — keep this tab's copy
// current so it never sends the cancelled one.
if (typeof window !== 'undefined') {
  window.addEventListener('storage', (event) => {
    if (event.key === 'refresh_token' && event.newValue) {
      useAuthStore.setState({ refreshToken: event.newValue });
    }
  });
}

export const getAccessToken = () => useAuthStore.getState().accessToken;
export const setSession = (session) => useAuthStore.getState().setSession(session);
export const clearSession = () => useAuthStore.getState().clearSession();

/** Sign out on purpose: ends the session, and forgets that this visit came from Simon Connect, so
 * nothing signs them back in by itself (signing out of Travora doesn't sign them out of Microsoft).
 * Coming in from Simon Connect again does. */
export const markSignedOut = () => {
  clearSession();
  forgetVisitSource();
};

/** Resolved role for guards, nav, and permission checks (read outside React). */
export const getResolvedRole = () => selectResolvedRole(useAuthStore.getState());
