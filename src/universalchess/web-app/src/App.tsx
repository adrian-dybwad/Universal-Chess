import { useEffect } from 'react';
import { BrowserRouter, Routes, Route, Link, Navigate } from 'react-router';
import { useTranslation } from 'react-i18next';
import { useDeviceLanguage } from './i18n/useDeviceLanguage';
import { BackgroundActivityBanner } from './components/BackgroundActivityBanner';
import { LegacyCaBanner } from './components/LegacyCaBanner';
import { UpdateBanner } from './components/UpdateBanner';
import { AppUpdateBanner } from './components/AppUpdateBanner';
import { useLiveStatus } from './stores/liveStatusStore';
import { runningWebBuild } from './utils/webBuild';
import { Navbar } from './components/Navbar';
import { DocumentTitle } from './components/DocumentTitle';
import { LoginPrompt } from './components/LoginPrompt';
import { GameStateProvider } from './components/GameStateProvider';
import { LiveBoard } from './pages/LiveBoard';
import { Games } from './pages/Games';
import { Analyze } from './pages/Analyze';
import { Positions } from './pages/Positions';
import { Settings } from './pages/Settings';
import { Licenses } from './pages/Licenses';
import { About } from './pages/About';
import { NotFound } from './pages/NotFound';
import './App.css';

/**
 * Application route table. Exported separately from the app shell so it can be
 * mounted in a MemoryRouter under test without the SSE/settings providers. The
 * trailing catch-all ("*") renders the 404 page for any unmatched URL.
 */
export function AppRoutes() {
  return (
    <Routes>
      {/* Home is the welcome/About content; the live board moved to /board. */}
      <Route path="/" element={<About />} />
      <Route path="/board" element={<LiveBoard />} />
      <Route path="/games" element={<Games />} />
      <Route path="/analyze/:gameId" element={<Analyze />} />
      <Route path="/positions" element={<Positions />} />
      <Route path="/positions/:category" element={<Positions />} />
      {/* Connectivity moved under Settings (matches the board's menu IA).
          Redirect the old top-level path to the new Settings tab so
          existing links and bookmarks keep working. */}
      <Route path="/connectivity" element={<Navigate to="/settings/connectivity" replace />} />
      <Route path="/settings" element={<Settings />} />
      <Route path="/settings/:tab" element={<Settings />} />
      <Route path="/licenses" element={<Licenses />} />
      {/* About is now the home page; keep the old path working for bookmarks. */}
      <Route path="/about" element={<Navigate to="/" replace />} />
      {/* Catch-all: any URL matching no route above renders the 404 page. */}
      <Route path="*" element={<NotFound />} />
    </Routes>
  );
}

/**
 * Main application component.
 * Layout matches original Flask template structure with Bulma classes.
 */
/**
 * App shell inside the providers. Kept as a separate component so it can use the
 * settings-store-driven `useDeviceLanguage` hook (which must run under the
 * GameStateProvider that seeds the store) and the translation hook.
 */
function AppShell() {
  const { t } = useTranslation();
  useDeviceLanguage();
  // The new-build notice compares these two ids: the build this page loaded,
  // and the build in index.html on disk from /events. The id is a hash of the
  // built files, so a republish that does not change the frontend keeps it.
  // The notice runs in the loaded bundle, so a fix to it takes effect on the
  // deploy after the one that ships it.
  const loadedBuild = runningWebBuild();
  const diskBuild = useLiveStatus()?.webBuild ?? null;
  const diskDiffers = diskBuild !== null && diskBuild !== loadedBuild;

  // Publish the sticky chrome's height so in-page sticky elements (the coach
  // remark on a phone) sit just below the nav rather than sliding under it.
  // Unset when height is 0 (jsdom, or a hidden chrome) so CSS can use its
  // fallback instead of sticking at top: 0.
  useEffect(() => {
    const chrome = document.querySelector('.app-chrome');
    if (!(chrome instanceof HTMLElement)) return;
    const apply = () => {
      const height = chrome.getBoundingClientRect().height;
      if (height > 0) {
        document.documentElement.style.setProperty('--app-chrome-height', `${height}px`);
      }
    };
    apply();
    if (typeof ResizeObserver === 'undefined') {
      return () => {
        document.documentElement.style.removeProperty('--app-chrome-height');
      };
    }
    const observer = new ResizeObserver(apply);
    observer.observe(chrome);
    return () => {
      observer.disconnect();
      document.documentElement.style.removeProperty('--app-chrome-height');
    };
  }, []);

  return (
    <>
      <DocumentTitle />
      <LoginPrompt />
      <div className="app">
        <div className="app-chrome">
          <LegacyCaBanner />
          <AppUpdateBanner />
          <UpdateBanner />
          <BackgroundActivityBanner />
          <Navbar />
        </div>

        <section className="section">
          <div className="container">
            <AppRoutes />
          </div>
        </section>

        <footer className="footer">
          <div className="content has-text-centered">
            <p>
              <strong>{t('nav.appName')}</strong> &mdash; {t('footer.tagline')}
              <br />
              <Link to="/">{t('footer.home')}</Link>
              {' • '}
              <a href="https://github.com/adrian-dybwad/Universal-Chess" target="_blank" rel="noopener noreferrer">
                {t('footer.github')}
              </a>
              {' • '}
              <Link to="/licenses">{t('footer.licenses')}</Link>
              {loadedBuild !== null && (
                <>
                  <br />
                  <span className="footer-build">{loadedBuild}</span>
                  {diskDiffers && (
                    <>
                      {' → '}
                      <span className="footer-build">{diskBuild}</span>
                    </>
                  )}
                </>
              )}
            </p>
          </div>
        </footer>
      </div>
    </>
  );
}

function App() {
  return (
    <BrowserRouter>
      <GameStateProvider>
        <AppShell />
      </GameStateProvider>
    </BrowserRouter>
  );
}

export default App;
