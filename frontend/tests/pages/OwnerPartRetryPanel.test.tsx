// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import OwnerPartRetryPanel from '@/pages/OwnerPartRetryPanel';
import { operations } from '@/api/operations';
import type { OpsParkedPart, OpsPartCommand } from '@/api/operations';

const meta = { observed_at: '2026-12-22T12:00:00Z', coverage_start: null,
  interval: { from: '2026-12-15T12:00:00Z', to: '2026-12-22T12:00:00Z', days: 7, timezone: 'UTC' } };
const part: OpsParkedPart = { id: 31, upload_id: '33333333-3333-4333-8333-333333333333', filename: 'film.mkv', part_number: 3,
  part_count: 10, size_bytes: 1024, attempts: 8, reason_code: 'telegram_send_failed', state_version: 1766404800000001,
  retry_available: true, retry_blocker: null, updated_at: meta.observed_at };
const command: OpsPartCommand = { id: '22222222-2222-4222-8222-222222222222', job_id: null, part_id: 31, part_number: 3,
  expected_version: part.state_version, reason: 'Session repaired', status: 'previewed', expires_at: '2026-12-22T12:05:00Z', result: {} };
const key = '11111111-1111-4111-8111-111111111111';

describe('owner part retry', () => {
  afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.unstubAllGlobals(); });
  beforeEach(() => {
    Object.defineProperty(HTMLDialogElement.prototype, 'showModal', { configurable: true, value() { this.setAttribute('open', ''); } });
    Object.defineProperty(HTMLDialogElement.prototype, 'close', { configurable: true, value() { this.removeAttribute('open'); } });
    vi.stubGlobal('crypto', { randomUUID: () => key });
  });

  function list(results: OpsParkedPart[]) {
    return vi.spyOn(operations, 'parkedParts').mockResolvedValue({ ...meta, results });
  }

  async function openPreview() {
    fireEvent.click(await screen.findByRole('button', { name: 'Review retry: film.mkv, Part 3 of 10' }));
    const dialog = await screen.findByRole('dialog', { name: 'Retry file part' });
    expect(within(dialog).getByRole('button', { name: 'Review retry' })).toBeDisabled();
    fireEvent.change(within(dialog).getByLabelText('Reason for retry'), { target: { value: ' Session repaired ' } });
    fireEvent.click(within(dialog).getByRole('button', { name: 'Review retry' }));
    return dialog;
  }

  it('shows loading, then an empty state, and an error state', async () => {
    const load = list([]);
    const { rerender } = render(<OwnerPartRetryPanel refreshToken={0} onQueued={vi.fn()} />);
    expect(screen.getByText('Loading file parts…')).toBeInTheDocument();
    expect(await screen.findByText('No failed file parts.')).toBeInTheDocument();
    load.mockRejectedValueOnce(new Error('offline'));
    rerender(<OwnerPartRetryPanel refreshToken={1} onQueued={vi.fn()} />);
    expect(await screen.findByRole('alert')).toHaveTextContent('Could not load failed file parts.');
  });

  it('labels parts plainly and offers no button for a blocked or unknown failure', async () => {
    list([part, { ...part, id: 32, part_number: 4, reason_code: 'something_new', retry_available: false, retry_blocker: 'This upload has expired.' }]);
    render(<OwnerPartRetryPanel refreshToken={0} onQueued={vi.fn()} />);
    expect(await screen.findByText('Part 3 of 10')).toBeInTheDocument();
    expect(screen.getByText('Telegram did not accept the part')).toBeInTheDocument();
    expect(screen.getByText('Transfer failed')).toBeInTheDocument();
    expect(screen.queryByText('something_new')).not.toBeInTheDocument();
    expect(screen.getByText('This upload has expired.')).toBeInTheDocument();
    expect(screen.getAllByRole('button', { name: /^Review retry: / })).toHaveLength(1);
  });

  it('previews, then confirms with one idempotency key across an uncertain response', async () => {
    list([part]);
    const onQueued = vi.fn();
    const preview = vi.spyOn(operations, 'partRetryPreview').mockResolvedValue({ command, effect: '' });
    const execute = vi.spyOn(operations, 'partRetryExecute').mockRejectedValueOnce(new Error('Connection lost'))
      .mockResolvedValue({ command: { ...command, status: 'accepted' } });
    render(<OwnerPartRetryPanel refreshToken={0} onQueued={onQueued} />);
    const dialog = await openPreview();
    const confirm = await within(dialog).findByRole('button', { name: 'Confirm retry' });
    expect(preview).toHaveBeenCalledWith(part, 'Session repaired');
    expect(execute).not.toHaveBeenCalled();
    fireEvent.click(confirm);
    expect(await within(dialog).findByRole('alert')).toHaveTextContent('Connection lost');
    fireEvent.click(within(dialog).getByRole('button', { name: 'Confirm retry' }));
    expect(await screen.findByRole('status')).toHaveTextContent('Part 3 of 10 queued for retry.');
    expect(execute.mock.calls).toEqual([[command.id, key], [command.id, key]]);
    expect(onQueued).toHaveBeenCalledTimes(1);
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
  });

  it('shows a conflict in the dialog and lets the owner cancel', async () => {
    list([part]);
    const onQueued = vi.fn();
    vi.spyOn(operations, 'partRetryPreview').mockRejectedValue(new Error('Part changed. Refresh and preview again.'));
    render(<OwnerPartRetryPanel refreshToken={0} onQueued={onQueued} />);
    const dialog = await openPreview();
    expect(await within(dialog).findByRole('alert')).toHaveTextContent('Part changed.');
    fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    expect(onQueued).not.toHaveBeenCalled();
  });
});
