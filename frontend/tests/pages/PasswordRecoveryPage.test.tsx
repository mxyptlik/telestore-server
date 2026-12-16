// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { afterEach, expect, it, vi } from 'vitest';
import PasswordRecoveryPage from '@/pages/PasswordRecoveryPage';
import { apiRequest } from '@/lib/api';

vi.mock('@/lib/api', () => ({ apiRequest: vi.fn() }));
afterEach(() => { cleanup(); vi.resetAllMocks(); });
function show(reset = false) {
  render(<MemoryRouter initialEntries={[reset ? '/reset/user/token/' : '/forgot/']}><Routes>
    <Route path="/forgot/" element={<PasswordRecoveryPage />} />
    <Route path="/reset/:uid/:token/" element={<PasswordRecoveryPage reset />} />
  </Routes></MemoryRouter>);
}
it('requests a reset and displays the neutral server confirmation', async () => {
  vi.mocked(apiRequest).mockResolvedValueOnce({ message: 'If an account matches that email, you will receive a password reset link.' });
  show();
  fireEvent.change(screen.getByLabelText('Email address'), { target: { value: 'person@example.test' } });
  fireEvent.click(screen.getByRole('button', { name: 'Send reset link' }));
  await screen.findByRole('status');
  expect(vi.mocked(apiRequest).mock.calls[0][0]).toBe('/auth/password-reset/request/');
  expect((vi.mocked(apiRequest).mock.calls[0][1]?.body as FormData).get('email')).toBe('person@example.test');
  expect(screen.queryByRole('button', { name: 'Send reset link' })).toBeNull();
});
it('validates matching passwords and submits the link token without automatic login', async () => {
  vi.mocked(apiRequest).mockResolvedValueOnce({ message: 'Your password has been changed. Sign in with your new password.' });
  show(true);
  fireEvent.change(screen.getByLabelText('New password'), { target: { value: 'SomePhrase!2049' } });
  fireEvent.change(screen.getByLabelText('Confirm new password'), { target: { value: 'other' } });
  fireEvent.click(screen.getByRole('button', { name: 'Save new password' }));
  expect(await screen.findByRole('alert')).toBeTruthy();
  expect(apiRequest).not.toHaveBeenCalled();
  fireEvent.change(screen.getByLabelText('Confirm new password'), { target: { value: 'SomePhrase!2049' } });
  fireEvent.click(screen.getByRole('button', { name: 'Save new password' }));
  await screen.findByRole('status');
  const body = vi.mocked(apiRequest).mock.calls[0][1]?.body as FormData;
  expect(body.get('uid')).toBe('user'); expect(body.get('token')).toBe('token');
  expect(screen.getByRole('link', { name: 'Back to sign in' }).getAttribute('href')).toBe('/auth/login/');
});
it('shows invalid-link feedback with a path to request another link', async () => {
  vi.mocked(apiRequest).mockRejectedValueOnce({ payload: { error: 'This reset link is invalid or has expired.' } });
  show(true);
  for (const label of ['New password', 'Confirm new password']) fireEvent.change(screen.getByLabelText(label), { target: { value: 'SomePhrase!2049' } });
  fireEvent.click(screen.getByRole('button', { name: 'Save new password' }));
  await waitFor(() => expect(screen.getByRole('alert').textContent).toContain('expired'));
  expect(screen.getByRole('link', { name: 'Request a new reset link' })).toBeTruthy();
});
