import { createRoot } from 'react-dom/client';
import { BrowserRouter, Route, Routes, useLocation } from 'react-router-dom';
import { useEffect } from 'react';
import { LandingContent } from './pages/LandingPage';
import { DocsContent } from './pages/DocsPage';
import DevelopersPage from './pages/DevelopersPage';
import './components.css';
import './app.css';

export function PublicSite() {
  const { pathname, search, hash } = useLocation();
  useEffect(() => {
    if (hash) document.getElementById(hash.slice(1))?.scrollIntoView();
    else window.scrollTo(0, 0);
    const title = document.querySelector('main h1')?.textContent;
    document.title = pathname.includes('/docs') ? `${title} · TeleStore Docs` : 'TeleStore · Self-hosted file storage';
  }, [pathname, search, hash]);

  return (
    <Routes>
      <Route path="/" element={<LandingContent />} />
      <Route path="/landing/" element={<LandingContent />} />
      <Route path="/developers/" element={<DevelopersPage />} />
      <Route path="/docs/*" element={<DocsContent />} />
    </Routes>
  );
}

createRoot(document.getElementById('root')!).render(
  <BrowserRouter basename={import.meta.env.BASE_URL}>
    <PublicSite />
  </BrowserRouter>
);
