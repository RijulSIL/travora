import { ArrowRight } from 'lucide-react';
import { useEffect, useState } from 'react';
import { Link, useLocation } from 'react-router-dom';

import AuthBrandPanel, { AuthMobileLogo } from '../../components/auth/AuthBrandPanel';
import { useSetPageTitle } from '../../context/PageTitleContext';
import { getLoginOptions, safeReturnTo, startMicrosoftSignIn } from '../../services/microsoftAuth';

const ERROR_BOX = 'rounded-lg border border-red-200 bg-red-50 p-3.5 text-sm text-red-700 font-medium shadow-sm';
const LINK = 'font-semibold text-brand hover:underline disabled:opacity-50';

/**
 * Where people land instead of being sent to Microsoft again, so nothing goes round in a loop:
 * `signed-out` after Sign out (sending them straight back would sign them in again at once), and
 * `error` when a Microsoft sign-in failed (cancelled, not allowed, no Travora account...). Nothing
 * here happens by itself; the person chooses. Other ways in: another Microsoft account, or the
 * password form at /login?password=1.
 */
export default function SignInStatusPage({ kind }) {
  const isError = kind === 'error';
  useSetPageTitle(isError ? 'Sign-in problem' : 'Signed out');
  const location = useLocation();
  const returnTo = safeReturnTo(location.state?.returnTo);
  const [microsoft, setMicrosoft] = useState(undefined); // undefined: still checking
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);

  useEffect(() => {
    let mounted = true;
    getLoginOptions()
      .then((options) => mounted && setMicrosoft(options?.microsoft || null))
      .catch(() => mounted && setMicrosoft(null));
    return () => {
      mounted = false;
    };
  }, []);

  const signIn = async (chooseAccount = false) => {
    setError(null);
    setBusy(true);
    try {
      await startMicrosoftSignIn(microsoft, { returnTo, chooseAccount }); // the page goes to Microsoft
    } catch (err) {
      setError(err.message || 'Could not start Microsoft sign-in');
      setBusy(false);
    }
  };

  const message = isError
    ? location.state?.error || 'Something went wrong while signing you in.'
    : 'You’ve signed out of Travora.';

  return (
    <div className="flex min-h-screen w-full bg-slate-50">
      <AuthBrandPanel />
      <div className="relative flex w-full items-center justify-center overflow-hidden bg-white p-6 lg:w-1/2 lg:p-12">
        <div className="relative z-10 w-full max-w-[400px]">
          <div className="mb-8 text-left">
            <AuthMobileLogo />
            <h1 className="text-3xl font-extrabold tracking-tight text-slate-900">
              {isError ? 'We couldn’t sign you in' : 'You’re signed out'}
            </h1>
            {isError ? null : <p className="mt-2 text-sm font-medium text-slate-500">{message}</p>}
          </div>

          {isError ? <div className={`${ERROR_BOX} mb-5`}>{String(message)}</div> : null}
          {error ? <div className={`${ERROR_BOX} mb-5`}>{String(error)}</div> : null}

          {microsoft === undefined ? null : microsoft ? (
            <>
              <button
                type="button"
                onClick={() => signIn(false)}
                disabled={busy}
                className="group btn-primary flex h-12 w-full items-center justify-center gap-2 text-[15px] font-bold shadow-lg shadow-brand/25 transition-all hover:-translate-y-0.5 hover:shadow-xl hover:shadow-brand/40"
              >
                {busy ? 'Opening Microsoft…' : isError ? 'Try again' : 'Sign in'}
                <ArrowRight size={18} className="transition-transform group-hover:translate-x-1" />
              </button>
              <div className="mt-6 flex flex-col items-start gap-2.5 text-[13px]">
                <button type="button" className={LINK} disabled={busy} onClick={() => signIn(true)}>
                  Use a different Microsoft account
                </button>
                <Link to="/login?password=1" className={LINK}>
                  Sign in with a password instead
                </Link>
              </div>
            </>
          ) : (
            <Link
              to="/login"
              className="group btn-primary flex h-12 w-full items-center justify-center gap-2 text-[15px] font-bold shadow-lg shadow-brand/25"
            >
              {isError ? 'Try again' : 'Sign in'}
              <ArrowRight size={18} className="transition-transform group-hover:translate-x-1" />
            </Link>
          )}

          <div className="mt-8 text-center lg:text-left">
            <Link to="/welcome" className="inline-flex items-center gap-1 text-[13px] font-semibold text-slate-400 hover:text-slate-600 transition-colors">
              &larr; Back to Landing Page
            </Link>
          </div>
        </div>
      </div>
    </div>
  );
}
