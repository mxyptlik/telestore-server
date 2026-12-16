// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import SettingsPage from '@/pages/SettingsPage';
import { apiRequest } from '@/lib/api';
import { useUiStore } from '@/store/uiStore';
const mocks = vi.hoisted(() => ({ refreshSession: vi.fn().mockResolvedValue(undefined), toast: vi.fn() }));
vi.mock('@/components/DashboardLayout', () => ({ default: ({ children }: { children: React.ReactNode }) => <main>{children}</main> }));
vi.mock('@/lib/auth', () => ({ useToast: () => ({ addToast: mocks.toast }), useAuth: () => ({ refreshSession: mocks.refreshSession }) }));
vi.mock('@/lib/api', () => ({ apiRequest: vi.fn() }));
const payload = { profile: { full_name: 'Ada User', email: 'ada@example.test' }, preferences: { theme: 'light', email_notifications: true, reduced_motion: false }, sessions: [{ session_key: 'this-session', is_current: true, expires_at: '2099-01-01', label: 'Current browser' }, { session_key: 'other-session', is_current: false, expires_at: '2099-01-01', label: 'Other browser' }], login_history: [] };
beforeEach(() => { useUiStore.setState({ theme: 'light', reducedMotion: false }); mocks.refreshSession.mockResolvedValue(undefined); });
afterEach(() => { cleanup(); vi.resetAllMocks(); });
describe('Account settings', () => {
  it('shows a retry state without empty editable forms when loading fails', async () => {
    vi.mocked(apiRequest).mockRejectedValueOnce(new Error('Unavailable'));
    render(<SettingsPage />);
    await screen.findByRole('alert');
    expect(screen.getByRole('button', { name: 'Try again' })).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Save profile' })).toBeNull();
  });
  it('refreshes the authenticated header identity after a profile change', async () => {
    vi.mocked(apiRequest).mockResolvedValueOnce(payload).mockResolvedValueOnce({ profile: { ...payload.profile, full_name: 'Ada Updated' } });
    render(<SettingsPage />); await screen.findByLabelText('Full name');
    fireEvent.change(screen.getByLabelText('Full name'), { target: { value: 'Ada Updated' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save profile' }));
    await waitFor(() => expect(mocks.refreshSession).toHaveBeenCalledTimes(1));
    expect((screen.getByLabelText('Full name') as HTMLInputElement).value).toBe('Ada Updated');
  });
  it('saves false booleans and immediately applies server-confirmed theme and motion', async () => {
    const preferences = { theme: 'dark', email_notifications: false, reduced_motion: true };
    vi.mocked(apiRequest).mockResolvedValueOnce(payload).mockResolvedValueOnce({ preferences });
    render(<SettingsPage />); await screen.findByLabelText('Appearance');
    fireEvent.change(screen.getByLabelText('Appearance'), { target: { value: 'dark' } });
    expect(screen.queryByRole('switch', { name: 'Email notifications' })).toBeNull();
    fireEvent.click(screen.getByRole('switch', { name: /Reduce motion/ }));
    expect(useUiStore.getState().theme).toBe('light');
    fireEvent.click(screen.getByRole('button', { name: 'Save preferences' }));
    await waitFor(() => expect(useUiStore.getState().theme).toBe('dark'));
    expect(useUiStore.getState().reducedMotion).toBe(true);
    const body = vi.mocked(apiRequest).mock.calls[1][1]?.body as FormData;
    expect(body.get('email_notifications')).toBe('true');
    expect(body.get('reduced_motion')).toBe('true');
  });
  it('keeps the saved appearance when a preference mutation fails', async () => {
    vi.mocked(apiRequest).mockResolvedValueOnce(payload).mockRejectedValueOnce(new Error('Unable to save'));
    render(<SettingsPage />); await screen.findByLabelText('Appearance');
    fireEvent.change(screen.getByLabelText('Appearance'), { target: { value: 'dark' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save preferences' }));
    await screen.findByText('Unable to save');
    expect(useUiStore.getState().theme).toBe('light');
  });
  it('does not remove an active session after a failed revoke', async () => {
    vi.spyOn(window, 'confirm').mockReturnValue(true);
    vi.mocked(apiRequest).mockResolvedValueOnce(payload).mockRejectedValueOnce(new Error('Revoke unavailable'));
    render(<SettingsPage />); await screen.findByText('Other browser');
    fireEvent.click(screen.getByRole('button', { name: 'Sign out Other browser' }));
    await screen.findByText('Revoke unavailable');
    expect(screen.getByText('Other browser')).toBeTruthy();
    expect(screen.queryByText('other-session')).toBeNull();
  });
});
