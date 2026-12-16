// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import { act, cleanup, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import LoginPage from '@/pages/LoginPage';
import SignupPage from '@/pages/SignupPage';
import { googleAuth } from '@/api/auth';

const mocks = vi.hoisted(() => ({ refreshSession: vi.fn(), addToast: vi.fn() }));
vi.mock('@/lib/auth', () => ({ useAuth: () => ({ refreshSession: mocks.refreshSession }), useToast: () => ({ addToast: mocks.addToast }) }));
vi.mock('@/lib/ui', () => ({ applyAnimatedEntrance: vi.fn() }));
vi.mock('@/api/auth', () => ({ googleAuth: vi.fn() }));

beforeEach(() => { mocks.refreshSession.mockResolvedValue(undefined); vi.mocked(googleAuth).mockResolvedValue({ status: 'success' }); });
afterEach(() => {
  cleanup(); delete window.google;
  document.querySelectorAll('script[data-google-identity="true"]').forEach(script => script.remove());
  vi.unstubAllEnvs(); vi.clearAllMocks();
});

it('discloses Telegram file storage before password registration', () => {
  vi.stubEnv('VITE_GOOGLE_CLIENT_ID', '');
  render(<MemoryRouter><SignupPage /></MemoryRouter>);

  expect(screen.getByText('TeleStore stores your uploaded files in Telegram channels.')).toBeVisible();
});

for (const [label, Page] of [['login', LoginPage], ['signup', SignupPage]] as const) {
  it(`${label}: shows a disabled pending option without loading Google when no ID is supplied`, () => {
    vi.stubEnv('VITE_GOOGLE_CLIENT_ID', '');
    render(<MemoryRouter><Page /></MemoryRouter>);
    expect(screen.getByRole('button', { name: 'Continue with Google — coming soon' })).toBeDisabled();
    expect(document.querySelector('script[data-google-identity="true"]')).toBeNull();
    expect(googleAuth).not.toHaveBeenCalled();
  });

  it(`${label}: renders the real Google option and uses existing authentication after configuration`, async () => {
    vi.stubEnv('VITE_GOOGLE_CLIENT_ID', 'configured-test-client-id');
    const initialize = vi.fn();
    const renderButton = vi.fn();
    window.google = { accounts: { id: { initialize, renderButton } } };
    const script = document.createElement('script'); script.dataset.googleIdentity = 'true'; document.head.appendChild(script);
    render(<MemoryRouter><Page /></MemoryRouter>);
    expect(screen.getByText('TeleStore stores your uploaded files in Telegram channels.')).toBeVisible();
    await waitFor(() => expect(renderButton).toHaveBeenCalledTimes(1));
    expect(screen.queryByRole('button', { name: 'Continue with Google — coming soon' })).toBeNull();
    const options = initialize.mock.calls[0][0];
    expect(options.client_id).toBe('configured-test-client-id');
    await act(async () => { await options.callback({ credential: 'mock-google-credential' }); });
    expect(googleAuth).toHaveBeenCalledWith('mock-google-credential');
    expect(mocks.refreshSession).toHaveBeenCalledTimes(1);
  });
}
