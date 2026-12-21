import { Navigate, Outlet, useLocation } from 'react-router-dom';
import { lazy, Suspense, useEffect, useState } from 'react';

import MicrosoftAutoSignIn from './auth/MicrosoftAutoSignIn';
import { autoSignInAllowed } from '../services/visitSource';
import api, { refreshSession } from '../services/api';
import { showToast } from '../store/toastStore';
import { useAuthStore } from '../store/authStore';
import BounceLoader from './ui/BounceLoader';

// One-off screens (first sign-in), loaded only for the people who need them.
const SetInitialPasswordPage = lazy(() => import('../pages/auth/SetInitialPasswordPage'));
const TravellerSetupPage = lazy(() => import('../pages/auth/TravellerSetupPage'));

export default function ProtectedRoute() {
  const location = useLocation();
  const [isBootstrapping, setIsBootstrapping] = useState(true);

  useEffect(() => {
    let mounted = true;
    const bootstrapSession = async () => {
      if (!useAuthStore.getState().isAuthenticated) {
        try {
          await refreshSession();
        } catch {
          /* allow redirect to public landing */
        }
      }

      if (!mounted) return;
      if (!useAuthStore.getState().isAuthenticated) {
        setIsBootstrapping(false);
        return;
      }

      try {
        if (!useAuthStore.getState().profile) {
          const { data } = await api.get('/me');
          useAuthStore.getState().setProfile(data);
        }
      } catch {
        const { user } = useAuthStore.getState();
        if (user?.role) {
          useAuthStore.getState().setProfile({
            role: user.role,
            full_name: user.full_name ?? null,
            email: user.email ?? null,
            pending_approvals_count: 0,
            payment_queue_total_inr: null,
            // The hardcoded, always-true baseline for every role (see permission_config_service.py's
            // BASELINE_PERMISSIONS) — RoleGuard/nav now read only from this list, so a degraded
            // session needs at least this much to still reach self-service pages.
            permissions: ['submit_claim', 'view_self'],
          });
          showToast(
            'Could not load full profile from the server. Using your signed-in role; some counts may be missing. You can retry after the page loads.',
            'error',
            {
              label: 'Retry',
              onClick: async () => {
                try {
                  const { data } = await api.get('/me');
                  useAuthStore.getState().setProfile(data);
                  showToast('Profile refreshed.', 'success');
                } catch {
                  showToast('Profile still unavailable.', 'error');
                }
              },
            },
          );
        } else {
          showToast('Could not load your account profile. Please sign in again.', 'error');
        }
      } finally {
        if (mounted) setIsBootstrapping(false);
      }
    };

    bootstrapSession();
    return () => {
      mounted = false;
    };
  }, []);

  // Only show the loader if the session check takes noticeably long, so fast loads don't
  // get a forced bounce-and-tick before the app opens.
  const [loaderShown, setLoaderShown] = useState(false);
  const [loaderFinished, setLoaderFinished] = useState(false);
  useEffect(() => {
    if (!isBootstrapping) return undefined;
    const id = setTimeout(() => setLoaderShown(true), 250);
    return () => clearTimeout(id);
  }, [isBootstrapping]);

  const isAuthenticated = useAuthStore((state) => state.isAuthenticated);
  const profile = useAuthStore((state) => state.profile);
  const user = useAuthStore((state) => state.user);
  const hasRoleForShell = Boolean(profile?.role ?? user?.role);
  // The tick means "you're in", so it only plays when the session check actually succeeded.
  const playTick = loaderShown && isAuthenticated && hasRoleForShell && !loaderFinished;

  if (isBootstrapping || playTick) {
    return loaderShown ? (
      <BounceLoader done={!isBootstrapping} onFinished={() => setLoaderFinished(true)} />
    ) : (
      <div className="min-h-screen bg-slate-50" />
    );
  }

  if (!isAuthenticated) {
    // The sign-in page first, and this page once they've signed in (e.g. a claim opened from an
    // approval email). A visit from Simon Connect goes straight to Microsoft and back instead.
    const here = `${location.pathname}${location.search}${location.hash}`;
    const signInPage = <Navigate to="/login" replace state={{ from: here }} />;
    return autoSignInAllowed() ? <MicrosoftAutoSignIn returnTo={here} fallback={signInPage} /> : signInPage;
  }

  if (!hasRoleForShell) {
    return (
      <div className="flex min-h-screen flex-col items-center justify-center gap-4 bg-slate-50 p-6 text-center text-sm text-slate-600">
        <p>Your session is missing role information. Please sign out and sign in again.</p>
        <a className="btn-primary text-ink no-underline" href="/">
          Back to home
        </a>
      </div>
    );
  }

  // Still on the temporary password from their welcome email: they set their own before anything else.
  if (profile?.must_change_password) {
    return (
      <Suspense fallback={<BounceLoader />}>
        <SetInitialPasswordPage />
      </Suspense>
    );
  }

  // Then their meal preference and ID (asked once; travel requests are filled in from them).
  if (profile?.needs_traveller_profile) {
    return (
      <Suspense fallback={<BounceLoader />}>
        <TravellerSetupPage />
      </Suspense>
    );
  }

  return <Outlet />;
}
