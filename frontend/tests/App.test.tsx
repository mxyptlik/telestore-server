// Route-level boundaries: public documentation and owner access must survive shell changes.
// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import '@testing-library/jest-dom/vitest';

const session = vi.hoisted(() => ({ fetch: vi.fn(), csrf: vi.fn(), account: vi.fn() }));
vi.mock('@/api/auth', () => ({ fetchSessionStatus: session.fetch }));
vi.mock('@/lib/api', () => ({ initCsrf: session.csrf, setUploadAccount: session.account }));
vi.mock('@/store/transferStore', () => ({ clearTransfers: vi.fn(), setTransferAccount: vi.fn() }));
vi.mock('@/components/UploadTray', () => ({ default: () => null }));
vi.mock('@/pages/UploadedFilesPage', () => ({ default: () => <h1>Real file route</h1> }));
vi.mock('@/pages/LandingPage', () => ({ default: () => <h1>Public landing</h1> }));
vi.mock('@/pages/LoginPage', () => ({ default: () => <h1>Sign in route</h1> }));
vi.mock('@/pages/SignupPage', () => ({ default: () => <h1>Sign up route</h1> }));
vi.mock('@/pages/ApiKeysPage', () => ({ default: () => null }));
vi.mock('@/pages/SettingsPage', () => ({ default: () => null }));
vi.mock('@/pages/RecycleBinPage', () => ({ default: () => null }));
vi.mock('@/pages/DocsPage', () => ({ default: () => <h1>Public documentation</h1> }));
vi.mock('@/pages/DevelopersPage', () => ({ default: () => <h1>Developer hub</h1> }));
vi.mock('@/pages/OperationsPage', () => ({ default: () => <h1>Owner data route</h1> }));

import App from '@/App';
function open(path: string) {
  render(
    <MemoryRouter initialEntries={[path]}>
      <App />
    </MemoryRouter>
  );
}
afterEach(cleanup);
beforeEach(() => {
  vi.resetAllMocks();
  session.csrf.mockResolvedValue(undefined);
});
describe('Application access boundaries', () => {
  it('keeps the developer hub public when session lookup fails', async () => {
    session.fetch.mockRejectedValue(new Error('offline'));
    open('/developers/');
    expect(await screen.findByRole('heading', { name: 'Developer hub' })).toBeVisible();
  });
  it('lets anonymous visitors read the SDK docs', async () => {
    session.fetch.mockResolvedValue({ authenticated: false, user: null });
    open('/docs/client-library/');
    expect(await screen.findByRole('heading', { name: 'Public documentation' })).toBeVisible();
  });
  it('keeps public documentation available when session lookup fails', async () => {
    session.fetch.mockRejectedValue(new Error('offline'));
    open('/docs/client-library/');
    expect(await screen.findByRole('heading', { name: 'Public documentation' })).toBeVisible();
  });
  it('redirects an anonymous private request to sign in', async () => {
    session.fetch.mockResolvedValue({ authenticated: false, user: null });
    open('/files/uploaded/');
    expect(await screen.findByRole('heading', { name: 'Sign in route' })).toBeVisible();
  });
  it('does not mistake an unavailable session for an empty account', async () => {
    session.fetch.mockRejectedValue(new Error('offline'));
    open('/files/uploaded/');
    expect(await screen.findByRole('heading', { name: 'Unable to connect' })).toBeVisible();
    expect(screen.queryByRole('heading', { name: 'Real file route' })).not.toBeInTheDocument();
  });
  it('does not render platform data for an ordinary or staff-only identity', async () => {
    session.fetch.mockResolvedValue({
      authenticated: true,
      user: { email: 'staff@example.invalid', is_superuser: false },
    });
    open('/owner/');
    expect(await screen.findByRole('heading', { name: 'Access restricted' })).toBeVisible();
    expect(screen.queryByRole('heading', { name: 'Owner data route' })).not.toBeInTheDocument();
  });
  it('renders the owner route only for the server-confirmed superuser', async () => {
    session.fetch.mockResolvedValue({
      authenticated: true,
      user: { email: 'owner@example.invalid', is_superuser: true },
      upload_max_file_bytes: 2_097_152_000,
    });
    open('/owner/');
    expect(await screen.findByRole('heading', { name: 'Owner data route' })).toBeVisible();
    expect(session.account).toHaveBeenCalledWith('owner@example.invalid', 2_097_152_000, { dedupCheck: undefined });
  });
  it('keeps the old dashboard address pointed at files', async () => {
    session.fetch.mockResolvedValue({
      authenticated: true,
      user: { email: 'user@example.invalid' },
    });
    open('/dashboard/');
    expect(await screen.findByRole('heading', { name: 'Real file route' })).toBeVisible();
  });
});
