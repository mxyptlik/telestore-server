// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import UploadTray from '@/components/UploadTray';
import { useTransfers, type Transfer } from '@/store/transferStore';
import { discardUnfinishedUpload } from '@/lib/resumableUpload';

vi.mock('@/lib/resumableUpload', () => ({ uploadResumableFileWithProgress: vi.fn(), listUnfinishedUploads: vi.fn(), discardUnfinishedUpload: vi.fn().mockResolvedValue(undefined) }));
afterEach(() => { cleanup(); act(() => useTransfers.setState({ transfers: [], unfinished: [] })); });

const base = { controller: new AbortController(), folderId: null };
function item(values: Partial<Transfer> & Pick<Transfer, 'id' | 'status'>): Transfer {
  return { ...base, name: `${values.id}.bin`, size: 10 * 1024 * 1024, progress: 0, message: '', ...values };
}

it('shows each state with honest wording and totals for files still moving', () => {
  act(() => useTransfers.setState({ transfers: [
    item({ id: 'sending', status: 'uploading', progress: 50, sentBytes: 5 * 1024 * 1024, speed: 1024 * 1024, eta: 5 }),
    item({ id: 'waiting', status: 'queued', message: 'Queued' }),
    item({ id: 'saving', status: 'processing', progress: 100, taskId: 't', message: 'Uploaded · saving to storage…' }),
    item({ id: 'done', status: 'success', progress: 100, message: 'Saved' }),
    item({ id: 'broken', status: 'failed', message: 'Upload interrupted' }),
  ] }));
  render(<UploadTray />);
  expect(screen.getByText(/Uploading 2 files/)).toBeInTheDocument();
  expect(screen.getByText('1.0 MB/s · 15 s left')).toBeInTheDocument();
  expect(document.body).toHaveTextContent('Uploading · 5.0 MB of 10 MB · 1.0 MB/s · 5 s left');
  expect(screen.getByText('Uploaded')).toBeInTheDocument();
  expect(document.body).toHaveTextContent('Uploaded · 10 MB · saving to storage…');
  expect(screen.getByText('Done')).toBeInTheDocument();
  expect(screen.getByText('Failed')).toBeInTheDocument();
  expect(document.body).toHaveTextContent('waiting.binQueued · 10 MBsaving.bin');
  expect(screen.getByRole('button', { name: 'Retry broken.bin' })).toBeInTheDocument();
  expect(screen.getByRole('button', { name: 'Pause all' })).toBeInTheDocument();
  expect(screen.getByLabelText('Total upload progress')).toHaveAttribute('value', '50');
  // One polite summary, not a live region per file.
  const live = document.querySelectorAll('[aria-live]');
  expect(live).toHaveLength(1);
  expect(live[0]).toHaveTextContent('2 uploading, 1 saving to storage, 1 done, 1 failed');
});

it('offers resume for unfinished uploads and lets them be discarded', async () => {
  act(() => useTransfers.setState({ unfinished: [{ upload_id: 'r1', filename: 'movie.mp4', size_bytes: 2048, received_bytes: 1024, expires_at: '2099-01-01T00:00:00Z' }] }));
  render(<UploadTray />);
  expect(screen.getByText(/You have 1 unfinished upload\./)).toBeInTheDocument();
  expect(screen.getByRole('button', { name: 'Choose files to resume' })).toBeInTheDocument();
  await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Discard unfinished upload movie.mp4' })); });
  expect(discardUnfinishedUpload).toHaveBeenCalledWith('r1');
  expect(screen.queryByText(/unfinished upload/)).not.toBeInTheDocument();
});

it('provides a folder picker', () => {
  render(<UploadTray />);
  expect(screen.getByLabelText('Upload a folder from your device')).toHaveAttribute('webkitdirectory');
});
