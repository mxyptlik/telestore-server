import { lazy, Suspense, useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type { ReactNode } from 'react';
import { Navigate, Route, Routes, useLocation } from 'react-router-dom';
import { initCsrf, setUploadAccount } from './lib/api';
import { safeAuthNext } from './lib/authRedirect';
import { fetchSessionStatus } from './api/auth';
import { AuthContext } from './lib/auth';
import type { UserSession, AuthContextValue } from './lib/auth';
import type { SessionResponse } from './lib/types';
import { useUiStore } from './store/uiStore';
import { queryClient } from './lib/queryClient';
import { clearTransfers, setTransferAccount } from './store/transferStore';
import ToastProvider from './components/ToastProvider';
import UploadTray from './components/UploadTray';
import LandingPage from './pages/LandingPage';
import LoginPage from './pages/LoginPage';
import SignupPage from './pages/SignupPage';
import PasswordRecoveryPage from './pages/PasswordRecoveryPage';
import ApiKeysPage from './pages/ApiKeysPage';
import UploadedFilesPage from './pages/UploadedFilesPage';
import RecycleBinPage from './pages/RecycleBinPage';
import SettingsPage from './pages/SettingsPage';
const UsagePage = lazy(() => import('./pages/UsagePage'));
const DocsPage = lazy(() => import('./pages/DocsPage'));
const DevelopersPage = lazy(() => import('./pages/DevelopersPage'));
const OperationsPage = lazy(() => import('./pages/OperationsPage'));

function RouteLoading() {
  return (
    <main className="app-loading" aria-busy="true">
      <div className="loading-mark" />
      <p role="status">Loading your workspace…</p>
    </main>
  );
}
function Protected({
  user,
  children,
  owner = false,
}: {
  user: UserSession;
  children: ReactNode;
  owner?: boolean;
}) {
  const location = useLocation();
  if (!user)
    return (
      <Navigate
        to={`/auth/login/?next=${encodeURIComponent(location.pathname + location.search)}`}
        replace
      />
    );
  if (owner && !user.is_superuser)
    return (
      <main className="app-loading">
        <h1>Access restricted</h1>
        <p>The owner console requires a superadmin account.</p>
        <a href="/files/uploaded/">Back to your files</a>
      </main>
    );
  return children;
}
export default function App() {
  const [loading, setLoading] = useState(true);
  const [sessionError, setSessionError] = useState(false);
  const [user, setUser] = useState<UserSession>(null);
  const identity = useRef<string | null>(null);
  const theme = useUiStore((s) => s.theme);
  const reducedMotion = useUiStore((s) => s.reducedMotion);
  const location = useLocation();
  const refreshSession = useCallback(async (): Promise<SessionResponse> => {
    const data = await fetchSessionStatus();
    const account = data.authenticated ? data.user?.email || null : null;
    if (identity.current !== account) {
      clearTransfers();
      queryClient.clear();
    }
    identity.current = account;
    setUploadAccount(account, data.upload_max_file_bytes, {
      dedupCheck: data.upload_dedup_check,
      split: data.upload_split?.enabled,
    });
    setTransferAccount(account);
    setUser(data.authenticated ? data.user : null);
    if (data.preferences) {
      useUiStore.getState().setTheme(data.preferences.theme);
      useUiStore.getState().setReducedMotion(data.preferences.reduced_motion);
    }
    setSessionError(false);
    return data;
  }, []);
  const boot = useCallback(async () => {
    setLoading(true);
    setSessionError(false);
    try {
      await initCsrf();
      await refreshSession();
    } catch {
      setSessionError(true);
    } finally {
      setLoading(false);
    }
  }, [refreshSession]);
  useEffect(() => {
    void boot();
  }, [boot]);
  useEffect(() => {
    document.documentElement.dataset.themePreference = theme;
    document.documentElement.dataset.reducedMotion = String(reducedMotion);
  }, [theme, reducedMotion]);
  useEffect(() => {
    const expired = () => {
      clearTransfers();
      queryClient.clear();
      setUploadAccount(null);
      setTransferAccount(null);
      identity.current = null;
      setUser(null);
    };
    window.addEventListener('telestore:session-expired', expired);
    return () => window.removeEventListener('telestore:session-expired', expired);
  }, []);
  const auth = useMemo<AuthContextValue>(
    () => ({ user, setUser, refreshSession }),
    [user, refreshSession]
  );
  const publicPath = [
    '/',
    '/landing/',
    '/developers/',
    '/docs/',
    '/docs/client-library/',
    '/auth/login/',
    '/auth/signup/',
    '/auth/forgot-password/',
  ].includes(location.pathname) || location.pathname.startsWith('/auth/reset-password/');
  return (
    <AuthContext.Provider value={auth}>
      <ToastProvider>
        <a className="app-skip" href="#main-content">
          Skip to content
        </a>
        <Suspense fallback={<RouteLoading />}>
          {!publicPath && loading ? (
            <RouteLoading />
          ) : !publicPath && sessionError ? (
            <main className="app-loading">
              <h1>Unable to connect</h1>
              <p>Your session could not be checked.</p>
              <button className="ts-button" onClick={() => void boot()}>
                Try again
              </button>
            </main>
          ) : (
            <Routes>
              <Route
                path="/"
                element={user ? <Navigate to="/files/uploaded/" replace /> : <LandingPage />}
              />
              <Route path="/landing/" element={<LandingPage />} />
              <Route path="/developers/" element={<DevelopersPage />} />
              <Route
                path="/auth/login/"
                element={
                  user ? <Navigate to={safeAuthNext(location.search)} replace /> : <LoginPage />
                }
              />
              <Route
                path="/auth/signup/"
                element={
                  user ? <Navigate to={safeAuthNext(location.search)} replace /> : <SignupPage />
                }
              />
              <Route path="/auth/forgot-password/" element={<PasswordRecoveryPage />} />
              <Route path="/auth/reset-password/:uid/:token/" element={<PasswordRecoveryPage reset />} />
              <Route path="/dashboard/" element={<Navigate to="/files/uploaded/" replace />} />
              <Route
                path="/files/uploaded/"
                element={
                  <Protected user={user}>
                    <UploadedFilesPage />
                  </Protected>
                }
              />
              <Route
                path="/files/recycle-bin/"
                element={
                  <Protected user={user}>
                    <RecycleBinPage />
                  </Protected>
                }
              />
              <Route path="/files/trash/" element={<Navigate to="/files/recycle-bin/" replace />} />
              <Route
                path="/api-keys/"
                element={
                  <Protected user={user}>
                    <ApiKeysPage />
                  </Protected>
                }
              />
              <Route path="/dashboard/usage/" element={<Protected user={user}><UsagePage /></Protected>} />
              <Route path="/docs/" element={<DocsPage />} />
              <Route path="/docs/client-library/" element={<DocsPage />} />
              <Route
                path="/dashboard/settings/"
                element={
                  <Protected user={user}>
                    <SettingsPage />
                  </Protected>
                }
              />
              <Route
                path="/dashboard/analytics/"
                element={<Navigate to="/dashboard/usage/" replace />}
              />
              <Route
                path="/owner/*"
                element={
                  <Protected user={user} owner>
                    <OperationsPage />
                  </Protected>
                }
              />
              <Route path="*" element={<Navigate to="/" replace />} />
            </Routes>
          )}
        </Suspense>
        {user && <UploadTray />}
      </ToastProvider>
    </AuthContext.Provider>
  );
}
