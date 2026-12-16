// @vitest-environment jsdom
import { afterEach, describe, expect, it, vi } from 'vitest';
import { apiRequest, uploadResumableFileWithProgress } from '@/lib/api';
import { clearTransfers, pollTransfer, queueFiles, retryTransfer, useTransfers } from '@/store/transferStore';
import type { UploadResponse } from '@/lib/types';

vi.mock('@/lib/api', () => ({ apiRequest: vi.fn(), uploadResumableFileWithProgress: vi.fn() }));
afterEach(() => { clearTransfers(); vi.useRealTimers(); vi.resetAllMocks(); });
async function flush() { for (let i = 0; i < 12; i++) await Promise.resolve(); }

describe('Route-independent transfer queue', () => {
  it('sends at most two files at once and drains queued files as slots free', async () => {
    const resolvers: ((value: UploadResponse) => void)[] = [];
    vi.mocked(uploadResumableFileWithProgress).mockImplementation(() => new Promise(resolve => resolvers.push(resolve)));
    queueFiles([new File(['a'], 'a.txt'), new File(['b'], 'b.txt'), new File(['c'], 'c.txt')]);
    expect(uploadResumableFileWithProgress).toHaveBeenCalledTimes(2);
    expect(useTransfers.getState().transfers.filter(item => item.status === 'queued')).toHaveLength(1);
    resolvers[0]({ status: 'success' }); await flush();
    expect(uploadResumableFileWithProgress).toHaveBeenCalledTimes(3);
    resolvers[1]({ status: 'success' }); resolvers[2]({ status: 'success' }); await flush();
    expect(useTransfers.getState().transfers.every(item => item.status === 'success')).toBe(true);
    expect(useTransfers.getState().transfers.every(item => item.file === undefined)).toBe(true);
  });
  it('checks uncertain server outcomes without resending the file', async () => {
    const staged: UploadResponse = { status: 'processing', task_id: 'task-1', upload_id: 7, requires_review: true };
    vi.mocked(uploadResumableFileWithProgress).mockResolvedValue(staged);
    vi.mocked(apiRequest).mockResolvedValue({ status: 'processing', task_id: 'task-1', requires_review: true });
    queueFiles([new File(['a'], 'a.txt')]); await flush();
    const item = useTransfers.getState().transfers[0];
    expect(item.status).toBe('review');
    retryTransfer(item.id); await flush();
    expect(apiRequest).toHaveBeenCalledWith('/files/upload/status/task-1/', expect.anything());
    expect(uploadResumableFileWithProgress).toHaveBeenCalledTimes(1);
    expect(useTransfers.getState().transfers[0].status).toBe('review');
  });
  it('never invokes a job retry when the server disallows retry', async () => {
    const staged: UploadResponse = { status: 'failed', task_id: 'task-2', upload_id: 8, message: 'Rejected' };
    vi.mocked(uploadResumableFileWithProgress).mockResolvedValue(staged);
    vi.mocked(apiRequest).mockResolvedValue({ status: 'failed', retry_allowed: false, message: 'Rejected' });
    queueFiles([new File(['a'], 'a.txt')]); await flush();
    retryTransfer(useTransfers.getState().transfers[0].id); await flush();
    expect(vi.mocked(apiRequest).mock.calls.some(call => String(call[0]).includes('/retry/'))).toBe(false);
    expect(uploadResumableFileWithProgress).toHaveBeenCalledTimes(1);
  });
  it('caps polling delays and stops waiting after ten minutes', async () => {
    vi.useFakeTimers();
    vi.mocked(apiRequest).mockResolvedValue({ status: 'processing', next_poll_after_seconds: 999999 });
    const outcome = pollTransfer('slow-task', new AbortController().signal).catch(error => error);
    await vi.advanceTimersByTimeAsync(600000);
    const error = await outcome;
    expect(error.message).toContain('Check status');
    expect(vi.mocked(apiRequest).mock.calls.length).toBe(40);
  });
});
