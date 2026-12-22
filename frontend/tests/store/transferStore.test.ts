// @vitest-environment jsdom
import { afterEach, describe, expect, it, vi } from 'vitest';
import { apiRequest } from '@/lib/api';
import { uploadResumableFileWithProgress } from '@/lib/resumableUpload';
import { ensureFolderTree } from '@/lib/folderUpload';
import { clearTransfers, pauseAll, pollTransfer, queueFiles, queueFolder, resumeAll, retryTransfer, SAVING_MESSAGE, summarize, useTransfers } from '@/store/transferStore';
import type { UploadResponse } from '@/lib/types';

vi.mock('@/lib/api', () => ({ apiRequest: vi.fn() }));
vi.mock('@/lib/resumableUpload', () => ({ uploadResumableFileWithProgress: vi.fn(), listUnfinishedUploads: vi.fn(), discardUnfinishedUpload: vi.fn() }));
vi.mock('@/lib/folderUpload', async importOriginal => ({ ...(await importOriginal<typeof import('@/lib/folderUpload')>()), ensureFolderTree: vi.fn() }));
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

describe('Upload panel states', () => {
  it('shows a received file as Uploaded and saving to storage until storage confirms', async () => {
    let finish: (value: UploadResponse) => void = () => undefined;
    vi.mocked(uploadResumableFileWithProgress).mockResolvedValue({ status: 'pending', task_id: 'task-9', upload_id: 9 } as UploadResponse);
    vi.mocked(apiRequest).mockImplementation(() => new Promise(resolve => { finish = resolve as typeof finish; }));
    queueFiles([new File(['abc'], 'a.txt')]); await flush();
    const item = useTransfers.getState().transfers[0];
    expect(item).toMatchObject({ status: 'processing', progress: 100, message: SAVING_MESSAGE, taskId: 'task-9' });
    expect(item.file).toBeUndefined();
    finish({ status: 'success', file_id: 'f-9' }); await flush();
    expect(useTransfers.getState().transfers[0]).toMatchObject({ status: 'success', message: 'Saved' });
  });
  it('frees the sending slot as soon as bytes are received', async () => {
    vi.mocked(uploadResumableFileWithProgress).mockResolvedValue({ status: 'pending', task_id: 't', upload_id: 1 } as UploadResponse);
    vi.mocked(apiRequest).mockImplementation(() => new Promise(() => undefined));
    queueFiles([new File(['a'], 'a'), new File(['b'], 'b'), new File(['c'], 'c')]); await flush();
    expect(uploadResumableFileWithProgress).toHaveBeenCalledTimes(3);
  });
  it('reports a file skipped by the duplicate check as already stored', async () => {
    vi.mocked(uploadResumableFileWithProgress).mockResolvedValue({ status: 'success', existing_file_id: 'old' } as UploadResponse);
    queueFiles([new File(['a'], 'a.txt')]); await flush();
    expect(useTransfers.getState().transfers[0]).toMatchObject({ status: 'success', message: 'Already in your files' });
  });
  it('pauses and resumes everything', async () => {
    const signals: AbortSignal[] = [];
    vi.mocked(uploadResumableFileWithProgress).mockImplementation((_file, options) => new Promise((_resolve, reject) => {
      signals.push(options!.signal!);
      options!.signal!.addEventListener('abort', () => reject(new DOMException('Stopped', 'AbortError')));
    }));
    queueFiles([new File(['a'], 'a'), new File(['b'], 'b'), new File(['c'], 'c')]); await flush();
    pauseAll(); await flush();
    expect(signals.every(signal => signal.aborted)).toBe(true);
    expect(useTransfers.getState().transfers.every(item => item.status === 'paused')).toBe(true);
    resumeAll(); await flush();
    expect(uploadResumableFileWithProgress).toHaveBeenCalledTimes(4);
    expect(useTransfers.getState().transfers.filter(item => item.status === 'uploading')).toHaveLength(2);
  });
  it('totals progress, speed and time left across files', () => {
    const base = { controller: new AbortController(), folderId: null, message: '' };
    const summary = summarize([
      { ...base, id: '1', name: 'a', size: 1000, progress: 50, sentBytes: 500, speed: 100, status: 'uploading' },
      { ...base, id: '2', name: 'b', size: 1000, progress: 0, status: 'queued' },
      { ...base, id: '3', name: 'c', size: 1000, progress: 100, status: 'success' },
    ]);
    expect(summary).toMatchObject({ size: 2000, sent: 500, speed: 100, eta: 15, percent: 25 });
    expect(summary.counts).toMatchObject({ uploading: 1, queued: 1, success: 1 });
  });
  it('recreates the folder tree and queues every file into its folder', async () => {
    vi.mocked(ensureFolderTree).mockResolvedValue(new Map([['', 'root'], ['Trip', 'f1'], ['Trip/Day 1', 'f2']]));
    vi.mocked(uploadResumableFileWithProgress).mockImplementation(() => new Promise(() => undefined));
    await queueFolder([
      { file: new File(['a'], 'a.jpg'), path: 'Trip/a.jpg' },
      { file: new File(['b'], 'b.jpg'), path: 'Trip/Day 1/b.jpg' },
    ], 'root');
    expect(ensureFolderTree).toHaveBeenCalledWith(['Trip/a.jpg', 'Trip/Day 1/b.jpg'], 'root');
    expect(useTransfers.getState().transfers.map(item => [item.path, item.folderId])).toEqual([['Trip/a.jpg', 'f1'], ['Trip/Day 1/b.jpg', 'f2']]);
  });
});
