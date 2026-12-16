// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { apiRequest } from '@/lib/api';
import OwnerBackupPanel from '@/pages/OwnerBackupPanel';

vi.mock('@/lib/api', () => ({ apiRequest: vi.fn() }));
const empty = { enabled: true, active: false, runs: [] };
beforeEach(() => { vi.clearAllMocks(); vi.mocked(apiRequest).mockResolvedValue(empty); });
afterEach(cleanup);

it('only starts a backup after the owner clicks Start backup', async () => {
  render(<OwnerBackupPanel />);
  const button = await screen.findByRole('button', { name: 'Start backup' });
  expect(apiRequest).toHaveBeenCalledTimes(1);
  fireEvent.click(button);
  await waitFor(() => expect(apiRequest).toHaveBeenCalledWith('/api/v1/ops/backups/', { method: 'POST' }));
  expect(await screen.findByText('Backup queued.')).toBeInTheDocument();
});

it('disables starting while a backup is active and shows recorded counts', async () => {
  vi.mocked(apiRequest).mockResolvedValue({ ...empty, active: true, runs: [{ id: 'one', status: 'processing',
    created_at: '2026-10-22T00:00:00Z', finished_at: null, succeeded: 5, failed: 1, skipped: 2, needs_attention: true }] });
  render(<OwnerBackupPanel />);
  expect(await screen.findByRole('button', { name: 'Backup in progress' })).toBeDisabled();
  expect(screen.getByText('Running')).toBeInTheDocument();
  expect(screen.getByText('Needs review')).toBeInTheDocument();
  expect(screen.getByText('5')).toBeInTheDocument();
});

it('shows deployment availability without fabricated runs', async () => {
  vi.mocked(apiRequest).mockResolvedValue({ ...empty, enabled: false });
  render(<OwnerBackupPanel />);
  expect(await screen.findByRole('button', { name: 'Start backup' })).toBeDisabled();
  expect(screen.getByText('Backups are disabled for this deployment.')).toBeInTheDocument();
  expect(screen.getByText('No backups yet.')).toBeInTheDocument();
});

it('preserves delivery uncertainty and refreshes history before allowing another attempt', async () => {
  vi.mocked(apiRequest).mockResolvedValueOnce(empty)
    .mockRejectedValueOnce(new Error('Backup delivery could not be confirmed.'))
    .mockResolvedValueOnce({ ...empty, active: true });
  render(<OwnerBackupPanel />);
  fireEvent.click(await screen.findByRole('button', { name: 'Start backup' }));
  expect(await screen.findByRole('alert')).toHaveTextContent('Backup delivery could not be confirmed.');
  await waitFor(() => expect(screen.getByRole('button', { name: 'Backup in progress' })).toBeDisabled());
});
