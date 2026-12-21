import { lazy, Suspense, useEffect, useState } from 'react';
import { Outlet } from 'react-router-dom';

import { PageTitleProvider } from '../../context/PageTitleContext';
import useLiveNavCounts from '../../hooks/useLiveNavCounts';
import TravellerMessagesPopup from '../travel/TravellerMessagesPopup';
import AppNavbar from './AppNavbar';
import AppSidebar from './AppSidebar';

// Only shown once, to new people; loaded when it's needed rather than with every page.
const WelcomeTour = lazy(() => import('../tour/WelcomeTour'));

export default function AppLayout() {
  const [mobileOpen, setMobileOpen] = useState(false);
  // The sidebar's "waiting on you" counts, kept current without reloading the page.
  useLiveNavCounts();

  useEffect(() => {
    document.body.style.overflow = mobileOpen ? 'hidden' : '';
    return () => {
      document.body.style.overflow = '';
    };
  }, [mobileOpen]);

  return (
    <PageTitleProvider>
      <div className="flex min-h-screen" style={{ background: '#f8f9fb' }}>
        {/* Desktop rail; also renders the mobile off-canvas sheet */}
        <AppSidebar mobileOpen={mobileOpen} onClose={() => setMobileOpen(false)} />

        <div className="flex min-w-0 flex-1 flex-col">
          <AppNavbar onOpenSidebar={() => setMobileOpen(true)} />

          {/* Content column is nearly the full width next to the sidebar, capped so lines
              don't get absurdly wide on an ultra-wide monitor — below md, margins would eat
              too much of a phone screen, so it's full-width with a small fixed padding instead. */}
          <main className="relative min-w-0 w-full px-4 pb-6 pt-4 md:mx-auto md:w-[95%] md:max-w-[1600px] md:px-0">
            <Outlet />
          </main>
        </div>
      </div>
      {/* The welcome tours on Home; opens the phone menu for sidebar stops. */}
      <Suspense fallback={null}>
        <WelcomeTour setMenuOpen={setMobileOpen} />
      </Suspense>
      {/* What the travel desk sent the traveller from the travel agent, waiting for their reply. */}
      <TravellerMessagesPopup />
    </PageTitleProvider>
  );
}
