import { useEffect, useRef, useState } from 'react';
import type { ReactNode } from 'react';
import { Link, NavLink, useLocation, useNavigate, useSearchParams } from 'react-router-dom';
import {
  BarChart3,
  Folder,
  Clock3,
  Share2,
  Star,
  Trash2,
  Code2,
  KeyRound,
  Settings2,
  ShieldCheck,
  Menu,
  X,
  Upload,
  ArrowUpRight,
  LogOut,
} from 'lucide-react';
import { useQuery } from '@tanstack/react-query';
import { apiRequest, setUploadAccount } from '../lib/api';
import { useAuth, useToast } from '../lib/auth';
import { clearTransfers } from '../store/transferStore';
import { formatBytes } from '../lib/format';
import Brand from './Brand';

type Summary = { storage_summary: { file_count: number; used_bytes: number } };
export default function DashboardLayout({ children }: { children: ReactNode }) {
  const [open, setOpen] = useState(false);
  const sidebarRef = useRef<HTMLElement>(null);
  const contentRef = useRef<HTMLDivElement>(null);
  const openerRef = useRef<HTMLButtonElement>(null);
  const [signingOut, setSigningOut] = useState(false);
  const { user, refreshSession } = useAuth();
  const { addToast } = useToast();
  const navigate = useNavigate();
  const location = useLocation();
  const [params] = useSearchParams();
  const owner = location.pathname.startsWith('/owner');
  const library = location.pathname === '/files/uploaded/';
  const view = params.get('view') || 'all';
  const usage = useQuery({
    queryKey: ['storage-summary', user?.email],
    queryFn: () => apiRequest<Summary>('/files/library/?folder=root&limit=1'),
    enabled: Boolean(user),
    staleTime: 30000,
  });
  const refreshUsage = usage.refetch;
  useEffect(() => {
    const updated = () => {
      void refreshUsage();
    };
    window.addEventListener('telestore:data-changed', updated);
    return () => window.removeEventListener('telestore:data-changed', updated);
  }, [refreshUsage]);
  useEffect(() => {
    setOpen(false);
  }, [location.pathname, location.search]);
  useEffect(() => {
    if (!open) return;
    const sidebar = sidebarRef.current;
    const content = contentRef.current;
    const opener = openerRef.current;
    const previousOverflow = document.body.style.overflow;
    if (content) content.inert = true;
    document.body.style.overflow = 'hidden';
    const focusables = () => Array.from(sidebar?.querySelectorAll<HTMLElement>('a[href],button:not([disabled]),input:not([disabled]),select:not([disabled]),[tabindex="0"]') || []).filter(el => el.getClientRects().length > 0);
    focusables()[0]?.focus();
    const escape = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setOpen(false);
      if (e.key === 'Tab') {
        const controls = focusables();
        const first = controls[0];
        const last = controls[controls.length - 1];
        if (e.shiftKey && document.activeElement === first) {
          e.preventDefault();
          last?.focus();
        } else if (!e.shiftKey && document.activeElement === last) {
          e.preventDefault();
          first?.focus();
        }
      }
    };
    const desktop = window.matchMedia('(min-width: 651px)');
    const closeOnDesktop = () => { if (desktop.matches) setOpen(false); };
    desktop.addEventListener('change', closeOnDesktop);
    document.addEventListener('keydown', escape);
    return () => {
      document.removeEventListener('keydown', escape);
      desktop.removeEventListener('change', closeOnDesktop);
      if (content) content.inert = false;
      document.body.style.overflow = previousOverflow;
      opener?.focus();
    };
  }, [open]);
  async function logout() {
    setSigningOut(true);
    try {
      await apiRequest('/auth/logout/json/', { method: 'POST' });
      clearTransfers();
      setUploadAccount(null);
      await refreshSession();
      navigate('/auth/login/');
    } catch {
      addToast('Unable to sign out. Try again.', 'error');
    } finally {
      setSigningOut(false);
    }
  }
  const name = user?.full_name || user?.name || user?.email?.split('@')[0] || 'Your account';
  const links = [
    { view: 'all', label: 'All files', Icon: Folder },
    { view: 'recent', label: 'Recent', Icon: Clock3 },
    { view: 'shared', label: 'Shared', Icon: Share2 },
    { view: 'starred', label: 'Starred', Icon: Star },
  ];
  return (
    <div className={`storage-shell ${owner ? 'owner-shell' : ''}`}>
      {open && (
        <button
          className="workspace-shade"
          aria-label="Close navigation"
          tabIndex={-1}
          onClick={() => setOpen(false)}
        />
      )}
      <aside ref={sidebarRef} className={`workspace-sidebar ${open ? 'is-open' : ''}`} id="workspace-sidebar" role={open ? 'dialog' : undefined} aria-modal={open ? true : undefined} aria-label={open ? 'Storage navigation' : undefined}>
        <div className="workspace-brand-row">
          <Brand to="/files/uploaded/" />
          <button
            className="ts-icon mobile-only"
            aria-label="Close navigation"
            onClick={() => setOpen(false)}
          >
            <X size={20} />
          </button>
        </div>
        <button
          className="ts-button workspace-upload"
          onClick={() => window.dispatchEvent(new CustomEvent('telestore:upload'))}
        >
          <Upload size={17} />
          Upload files
        </button>
        <nav aria-label="Storage navigation">
          {links.map(({ view: target, label, Icon }) => (
            <Link
              key={target}
              to={`/files/uploaded/?view=${target}`}
              className={`workspace-nav ${library && view === target ? 'active' : ''}`}
              aria-current={library && view === target ? 'page' : undefined}
            >
              <Icon size={18} />
              <span>{label}</span>
            </Link>
          ))}
          <div className="workspace-divider" />
          <NavLink
            to="/files/recycle-bin/"
            className={({ isActive }) => `workspace-nav ${isActive ? 'active' : ''}`}
          >
            <Trash2 size={18} />
            Trash
          </NavLink>
          <p className="workspace-nav-heading">Workspace</p>
          <NavLink to="/dashboard/usage/" className={({ isActive }) => `workspace-nav ${isActive ? 'active' : ''}`}><BarChart3 size={18} />Usage</NavLink>
          <NavLink
            to="/api-keys/"
            className={({ isActive }) => `workspace-nav ${isActive ? 'active' : ''}`}
          >
            <KeyRound size={18} />
            API keys
          </NavLink>
          <Link className="workspace-nav" to="/docs/client-library/">
            <Code2 size={18} />
            Developer docs
          </Link>
          <NavLink
            to="/dashboard/settings/"
            className={({ isActive }) => `workspace-nav ${isActive ? 'active' : ''}`}
          >
            <Settings2 size={18} />
            Settings
          </NavLink>
          {user?.is_superuser && (
            <NavLink
              to="/owner/"
              className={({ isActive }) =>
                `workspace-nav workspace-admin ${isActive ? 'active' : ''}`
              }
            >
              <ShieldCheck size={18} />
              Owner console
            </NavLink>
          )}
        </nav>
        <div className="workspace-bottom">
          <div className="workspace-usage">
            <span>
              <Folder size={15} />
              Storage
            </span>
            <Link to="/dashboard/usage/">Manage</Link>
          </div>
          <p className="workspace-used">
            {usage.data
              ? `${formatBytes(usage.data.storage_summary.used_bytes)} used · ${usage.data.storage_summary.file_count} files`
              : usage.isError
                ? 'Usage unavailable'
                : 'Loading usage…'}
          </p>
          <div className="workspace-identity">
            <span className="workspace-avatar">{name.slice(0, 1).toUpperCase()}</span>
            <div>
              <strong>{name}</strong>
              <small>{user?.is_superuser ? 'Project owner' : 'Personal account'}</small>
            </div>
            <button
              className="ts-icon"
              aria-label="Sign out"
              title="Sign out"
              disabled={signingOut}
              onClick={() => void logout()}
            >
              <LogOut size={16} />
            </button>
          </div>
        </div>
      </aside>
      <div ref={contentRef} className="workspace-column">
        <header className="workspace-header">
          <button
            className="ts-icon mobile-only"
            aria-label="Open navigation"
            ref={openerRef}
            aria-expanded={open}
            aria-controls="workspace-sidebar"
            onClick={() => setOpen(true)}
          >
            <Menu size={20} />
          </button>
          <span className="workspace-header-label">{owner ? 'Owner console' : 'My storage'}</span>
          <div>
            <Link to="/landing/">
              Website
              <ArrowUpRight size={14} />
            </Link>
            <button
              className="ts-icon mobile-only"
              aria-label="Upload files"
              onClick={() => window.dispatchEvent(new CustomEvent('telestore:upload'))}
            >
              <Upload size={18} />
            </button>
            <Link
              className="workspace-avatar"
              to="/dashboard/settings/"
              aria-label="Account settings"
            >
              {name.slice(0, 1).toUpperCase()}
            </Link>
          </div>
        </header>
        <main className="workspace-main" id="main-content">
          {children}
        </main>
      </div>
    </div>
  );
}
