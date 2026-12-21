import { lazy, Suspense, useEffect, useState } from 'react';
import { Navigate, useNavigate } from 'react-router-dom';

import MicrosoftAutoSignIn from '../components/auth/MicrosoftAutoSignIn';
import { currentRefreshToken, refreshSession } from '../services/api';
import { completeMicrosoftSignIn, microsoftCallbackParams } from '../services/microsoftAuth';
import { autoSignInAllowed } from '../services/visitSource';
import { useAuthStore } from '../store/authStore';

// Only guests see it; signed-in people go straight on to the app without loading it.
const LandingPage = lazy(() => import('./LandingPage'));
const landing = (
  <Suspense fallback={null}>
    <LandingPage />
  </Suspense>
);

/**
 * Public `/`: sends authenticated users to the app dashboard. Guests get the landing page, except
 * those who came from Simon Connect (/?source=simonconnect), who go straight to Microsoft sign-in.
 * Also where Microsoft sends the browser back to after signing in (the redirect URI is the site's
 * own address), so it finishes that sign-in first and opens the page they'd asked for — or, if it
 * failed, the sign-in error page (never straight back to Microsoft).
 */
export default function PublicIndex() {
  const navigate = useNavigate();
  const [ready, setReady] = useState(false);
  const [microsoftCallback] = useState(() => microsoftCallbackParams());
  const isAuthenticated = useAuthStore((s) => s.isAuthenticated);

  useEffect(() => {
    if (!microsoftCallback) return undefined;
    let mounted = true;
    completeMicrosoftSignIn(microsoftCallback)
      .then(({ returnTo }) => {
        if (mounted) navigate(returnTo, { replace: true });
      })
      .catch((err) => {
        if (mounted) {
          navigate('/sign-in-error', { replace: true, state: { error: err.message, returnTo: err.returnTo } });
        }
      });
    return () => {
      mounted = false;
    };
  }, [microsoftCallback, navigate]);

  useEffect(() => {
    if (microsoftCallback) return undefined;
    let mounted = true;
    (async () => {
      if (!useAuthStore.getState().isAuthenticated) {
        try {
          if (currentRefreshToken()) await refreshSession();
        } catch {
          /* stay logged out */
        }
      }
      if (mounted) setReady(true);
    })();
    return () => {
      mounted = false;
    };
  }, [microsoftCallback]);

  if (microsoftCallback) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-slate-50 text-sm text-slate-600">
        Signing you in with Microsoft…
      </div>
    );
  }

  if (!ready) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-slate-50 text-sm text-slate-600">Loading…</div>
    );
  }

  if (isAuthenticated) {
    return <Navigate to="/dashboard" replace />;
  }

  if (autoSignInAllowed()) {
    return <MicrosoftAutoSignIn returnTo="/dashboard" fallback={landing} />;
  }

  return landing;
}
