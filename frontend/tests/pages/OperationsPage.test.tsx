// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import type { ReactNode } from 'react';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import OperationsPage from '@/pages/OperationsPage';
import { operations } from '@/api/operations';

vi.mock('@/components/DashboardLayout', () => ({ default: ({ children }: { children: ReactNode }) => <main>{children}</main> }));
vi.mock('@/api/operations', () => ({ operations: { overview: vi.fn(), services: vi.fn(), incidents: vi.fn(), users: vi.fn(), series: vi.fn(), failedUploads: vi.fn(), retryPreview: vi.fn(), retryExecute: vi.fn(),
  parkedParts: vi.fn(), partRetryPreview: vi.fn(), partRetryExecute: vi.fn() } }));

const meta = { observed_at: '2026-10-21T12:00:00Z', coverage_start: '2026-10-21T00:00:00Z',
  interval: { from: '2026-10-14T12:00:00Z', to: '2026-10-21T12:00:00Z', days: 7, timezone: 'UTC' } };

describe('owner operations', () => {
  afterEach(() => { cleanup(); vi.unstubAllGlobals(); });
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(operations.overview).mockResolvedValue({ ...meta, jobs: { pending: 2, processing: 1, failed: 0 }, metrics: {
      customer_accounts: { value: 12, unit: 'count', status: 'available' },
      processed_files: { value: 0, unit: 'count', status: 'partial' },
      processed_bytes: { value: null, unit: 'bytes', status: 'not_collected' }
    } });
    vi.mocked(operations.services).mockResolvedValue({ ...meta, controls: [], services: [{ name: 'Broker', status: 'not_collected', detail: 'No probe installed.', observed_at: null }] });
    vi.mocked(operations.incidents).mockResolvedValue({ ...meta, results: [] });
    vi.mocked(operations.users).mockResolvedValue({ ...meta, total: 0, page: 1, page_size: 25, results: [] });
    vi.mocked(operations.series).mockResolvedValue({ ...meta, metric: 'signups', buckets: [{ date: '2026-10-21', value: 0, status: 'available', partial: true }] });
    vi.mocked(operations.failedUploads).mockResolvedValue({ ...meta, results: [] });
    vi.mocked(operations.parkedParts).mockResolvedValue({ ...meta, results: [] });
  });

  it('shows observed data without presenting missing collectors as healthy', async () => {
    render(<OperationsPage />);
    await screen.findByText('12');
    expect(screen.getByText('No probe installed.')).toBeInTheDocument();
    expect(screen.getByText('not collected')).toBeInTheDocument();
    expect(screen.getByText('Since collection began')).toBeInTheDocument();
    expect(screen.queryByText('healthy')).not.toBeInTheDocument();
    expect(screen.getByText('No open incidents recorded.')).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText('Period'), { target: { value: '30' } });
    await waitFor(() => expect(operations.overview).toHaveBeenLastCalledWith(30, expect.any(AbortSignal)));
  });

  it('does not render platform metrics after server-side owner denial', async () => {
    vi.mocked(operations.overview).mockRejectedValue(Object.assign(new Error('forbidden'), { status: 403 }));
    render(<OperationsPage />);
    expect(await screen.findByRole('alert')).toHaveTextContent('reserved for the project owner');
    expect(screen.queryByRole('region', { name: 'Platform metrics' })).not.toBeInTheDocument();
    expect(screen.queryByText('12')).not.toBeInTheDocument();
  });

  it('submits account search without filtering a fabricated local list', async () => {
    render(<OperationsPage />);
    await screen.findByText('No matching accounts.');
    fireEvent.change(screen.getByLabelText('Search accounts'), { target: { value: 'alice@example.test' } });
    fireEvent.click(screen.getByRole('button', { name: 'Search' }));
    await waitFor(() => expect(operations.users).toHaveBeenLastCalledWith(1, 'alice@example.test', expect.any(AbortSignal)));
  });

  it('previews a retry and reuses its idempotency key after an uncertain response', async () => {
    Object.defineProperty(HTMLDialogElement.prototype, 'showModal', { configurable: true, value() { this.setAttribute('open', ''); } });
    Object.defineProperty(HTMLDialogElement.prototype, 'close', { configurable: true, value() { this.removeAttribute('open'); } });
    vi.stubGlobal('crypto', { randomUUID: () => '11111111-1111-4111-8111-111111111111' });
    const job = { id: 8, filename: 'report.pdf', size_bytes: 50, phase: 'failed', state_version: 4,
      reason_code: 'provider_rejected', retry_available: true, retry_blocker: null, updated_at: meta.observed_at };
    const command = { id: '22222222-2222-4222-8222-222222222222', job_id: 8, expected_version: 4,
      reason: 'Connection repaired', status: 'previewed', expires_at: '2026-10-21T12:05:00Z', result: {} };
    vi.mocked(operations.failedUploads).mockResolvedValue({ ...meta, results: [job] });
    vi.mocked(operations.retryPreview).mockResolvedValue({ command, effect: 'Queue one attempt.' });
    vi.mocked(operations.retryExecute).mockRejectedValueOnce(new Error('Connection lost')).mockResolvedValue({ command: { ...command, status: 'accepted' } });
    render(<OperationsPage />);
    fireEvent.click(await screen.findByRole('button', { name: 'Review retry' }));
    const dialog = await screen.findByRole('dialog', { name: 'Retry upload' });
    fireEvent.change(within(dialog).getByLabelText('Reason for retry'), { target: { value: 'Connection repaired' } });
    fireEvent.click(within(dialog).getByRole('button', { name: 'Review retry' }));
    fireEvent.click(await within(dialog).findByRole('button', { name: 'Confirm retry' }));
    await within(dialog).findByText('Connection lost');
    fireEvent.click(within(dialog).getByRole('button', { name: 'Confirm retry' }));
    await screen.findByText('Retry queued.');
    expect(operations.retryPreview).toHaveBeenCalledWith(job, 'Connection repaired');
    expect(operations.retryExecute).toHaveBeenNthCalledWith(1, command.id, '11111111-1111-4111-8111-111111111111');
    expect(operations.retryExecute).toHaveBeenNthCalledWith(2, command.id, '11111111-1111-4111-8111-111111111111');
  });
});
