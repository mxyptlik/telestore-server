// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { setUploadAccount } from '@/lib/api';
import {
  DEDUP_PRECHECK_MAX_BYTES,
  RESUME_KEY_PREFIX,
  listUnfinishedUploads,
  discardUnfinishedUpload,
  resetUploadBudget,
  savedResumeRecords,
  setUploadBackoffScale,
  uploadResumableFileWithProgress,
} from '@/lib/resumableUpload';
import { FakeUploadServer, bytes, sha256 } from './fakeUploadServer';

let server: FakeUploadServer;
function last<T>(items: T[]): T {
  return items[items.length - 1];
}
let sequence = 0;
function makeFile(content: Uint8Array, name?: string, lastModified = 1000) {
  sequence++;
  return new File([content as BlobPart], name ?? `case-${sequence}.bin`, { lastModified });
}

beforeEach(() => {
  localStorage.clear();
  sessionStorage.clear();
  resetUploadBudget();
  setUploadBackoffScale(0.001);
  server = new FakeUploadServer().install();
  setUploadAccount('owner@example.test');
});
afterEach(() => {
  setUploadAccount(null);
  setUploadBackoffScale(1);
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe('Browser resumable upload', () => {
  it('rejects a file above the deployment limit before reading it or opening a receipt', async () => {
    setUploadAccount('owner@example.test', 2);
    const file = makeFile(bytes(3));
    const slice = vi.spyOn(file, 'slice');
    await expect(uploadResumableFileWithProgress(file)).rejects.toThrow('1 byte and 2 bytes');
    expect(slice).not.toHaveBeenCalled();
    expect(server.fetch).not.toHaveBeenCalled();
  });

  it('sends parallel chunks out of order and finalizes with the streamed SHA-256', async () => {
    const content = bytes(10 * 1024 + 7);
    server.latency = 5;
    const progress: number[] = [];
    const result = await uploadResumableFileWithProgress(makeFile(content), { onProgress: value => progress.push(value) });
    expect(result).toMatchObject({ status: 'pending', task_id: 'task-101', upload_id: 101 });
    expect(server.created[0]).toMatchObject({ parallel: true });
    const record = server.receipts.get('receipt-1')!;
    expect(record.mode).toBe('parallel');
    expect(Array.from(record.bytes)).toEqual(Array.from(content));
    expect(server.peak).toBeGreaterThanOrEqual(2);
    expect(server.peak).toBeLessThanOrEqual(3);
    expect(server.completions).toEqual([{ id: 'receipt-1', sha256: await sha256(content) }]);
    expect(last(progress)).toBe(100);
    expect(localStorage.length).toBe(0);
  });

  it('starts sending before reading the whole file (no hashing pre-pass)', async () => {
    const content = bytes(64 * 1024 * 4);
    server.chunkMax = 64 * 1024;
    const file = makeFile(content);
    let read = 0;
    const original = file.slice.bind(file);
    vi.spyOn(file, 'slice').mockImplementation((start?: number, end?: number) => {
      read += (end ?? file.size) - (start ?? 0);
      return original(start, end);
    });
    let readAtFirstSend = -1;
    server.beforeSend = () => {
      if (readAtFirstSend < 0) readAtFirstSend = read;
    };
    await uploadResumableFileWithProgress(file);
    // Only the resume probe (head + tail) and the first chunk were read.
    expect(readAtFirstSend).toBeLessThanOrEqual(64 * 1024 * 3);
    expect(readAtFirstSend).toBeLessThan(content.length);
  });

  it('falls back to sequential chunks when the server does not negotiate parallel', async () => {
    server.parallel = false;
    const content = bytes(4096 + 3);
    await uploadResumableFileWithProgress(makeFile(content));
    expect(server.peak).toBe(1);
    const starts = server.patches.map(item => item.start);
    expect(starts).toEqual([...starts].sort((a, b) => a - b));
    expect(server.completions[0].sha256).toBe(await sha256(content));
  });

  it('honours the per-file escape hatch', async () => {
    server.latency = 5;
    await uploadResumableFileWithProgress(makeFile(bytes(8192)), { maxParallel: 1 });
    expect(server.peak).toBe(1);
  });

  it('resumes after a refresh from the chunks the server already has', async () => {
    const content = bytes(8 * 1024);
    const controller = new AbortController();
    server.latency = 1;
    server.onPatch = () => {
      if (server.patches.length === 3) controller.abort();
    };
    await expect(uploadResumableFileWithProgress(makeFile(content, 'movie.mp4'), { signal: controller.signal })).rejects.toThrow();
    server.onPatch = undefined;
    expect(savedResumeRecords('owner@example.test')).toHaveLength(1);
    const received = server.receipts.get('receipt-1')!.ranges.length;
    expect(received).toBeGreaterThan(0);
    const before = server.patches.length;
    // A new page: a different File object for the same file on disk.
    const result = await uploadResumableFileWithProgress(makeFile(content, 'movie.mp4'));
    expect(result).toMatchObject({ status: 'pending' });
    expect(server.created).toHaveLength(1);
    const resent = server.patches.slice(before).filter(item => item.id === 'receipt-1').length;
    expect(resent).toBeLessThanOrEqual(8 - received);
    expect(Array.from(server.receipts.get('receipt-1')!.bytes)).toEqual(Array.from(content));
    expect(last(server.completions).sha256).toBe(await sha256(content));
  });

  it('keeps different contents with identical metadata apart', async () => {
    server.chunkFailures = [{ status: 400 }, { status: 400 }];
    const first = makeFile(bytes(3000, 1), 'same.bin', 5);
    const second = new File([bytes(3000, 2) as BlobPart], 'same.bin', { lastModified: 5 });
    await expect(uploadResumableFileWithProgress(first)).rejects.toMatchObject({ status: 400 });
    await expect(uploadResumableFileWithProgress(second)).rejects.toMatchObject({ status: 400 });
    expect(server.created).toHaveLength(2);
  });

  it('separates resume records by account', async () => {
    server.chunkFailures = [{ status: 400 }, { status: 400 }];
    const file = makeFile(bytes(2000));
    await expect(uploadResumableFileWithProgress(file)).rejects.toThrow();
    setUploadAccount('other@example.test');
    await expect(uploadResumableFileWithProgress(file)).rejects.toThrow();
    expect(server.created).toHaveLength(2);
    expect(Object.keys(localStorage).filter(key => key.startsWith(RESUME_KEY_PREFIX))).toHaveLength(2);
  });

  it('waits its turn while the account\'s other uploads fill the server cap', async () => {
    server.chunkFailures = Array.from({ length: 30 }, () => ({
      status: 429, headers: { 'Retry-After': '0' }, body: { code: 'too_many_user_chunks' },
    }));
    const content = bytes(4096);
    await expect(uploadResumableFileWithProgress(makeFile(content))).resolves.toMatchObject({ status: 'pending' });
    expect(last(server.completions).sha256).toBe(await sha256(content));
  });

  it('stops on a permanent chunk rejection and retains its receipt', async () => {
    server.chunkFailures = [{ status: 413, body: { error: 'Chunk exceeds declared upload size' } }];
    await expect(uploadResumableFileWithProgress(makeFile(bytes(500)))).rejects.toMatchObject({ status: 413 });
    expect(savedResumeRecords('owner@example.test')).toHaveLength(1);
  });

  it('retries 429 with Retry-After and transient failures, then completes', async () => {
    server.chunkFailures = [
      { status: 429, headers: { 'Retry-After': '0.01' }, body: { code: 'too_many_parallel_chunks' } },
      { status: 503 },
      { status: 'network' },
      { status: 409, headers: { 'Retry-After': '0' }, body: { code: 'range_in_flight' } },
    ];
    const content = bytes(4096);
    await uploadResumableFileWithProgress(makeFile(content));
    expect(Array.from(server.receipts.get('receipt-1')!.bytes)).toEqual(Array.from(content));
  });

  it('bounds repeated failures and keeps the receipt for a later resume', async () => {
    server.chunkFailures = Array.from({ length: 40 }, () => ({ status: 'network' as const }));
    await expect(uploadResumableFileWithProgress(makeFile(bytes(4096)))).rejects.toThrow('saved position');
    expect(server.created).toHaveLength(1);
    expect(savedResumeRecords('owner@example.test')).toHaveLength(1);
  });

  it('recovers the exact existing job when a completion response is lost', async () => {
    server.completeFailures = ['lost'];
    const result = await uploadResumableFileWithProgress(makeFile(bytes(1500)));
    expect(result).toMatchObject({ status: 'pending', task_id: 'task-101', upload_id: 101 });
    expect(server.completions).toHaveLength(1);
    expect(localStorage.length).toBe(0);
  });

  // Restored after the Stage 1 rewrite dropped them: each protects against a
  // duplicate upload or a lost receipt.
  it('keeps the saved receipt when the session has expired instead of creating another upload', async () => {
    const file = makeFile(bytes(1500));
    server.chunkFailures = [{ status: 400 }];
    await expect(uploadResumableFileWithProgress(file)).rejects.toMatchObject({ status: 400 });
    const sent = server.patches.length;
    server.fetch.mockResolvedValueOnce(server.json({ error: 'Sign in' }, 401));
    await expect(uploadResumableFileWithProgress(file)).rejects.toMatchObject({ status: 401 });
    expect(server.created).toHaveLength(1);
    expect(server.patches).toHaveLength(sent);
    expect(savedResumeRecords('owner@example.test')).toHaveLength(1);
  });

  it('retries the same finalizing receipt after an interrupted completion without resending bytes', async () => {
    const file = makeFile(bytes(1500));
    server.completeFailures = [{ status: 'network' }];
    const original = server.fetch.getMockImplementation()!;
    server.fetch.mockImplementation(async (input, init) => {
      const response = original(input, init);
      if (String(input).endsWith('/complete/') && server.completions.length === 1) server.receipts.get('receipt-1')!.status = 'finalizing';
      return response;
    });
    await expect(uploadResumableFileWithProgress(file)).rejects.toThrow('Unable to confirm completion');
    const sent = server.patches.length;
    await expect(uploadResumableFileWithProgress(file)).resolves.toMatchObject({ status: 'pending', upload_id: 101 });
    expect(server.completions.map(item => item.id)).toEqual(['receipt-1', 'receipt-1']);
    expect(server.created).toHaveLength(1);
    expect(server.patches).toHaveLength(sent);
    expect(localStorage.length).toBe(0);
  });

  it('reports a full disk and completes the same receipt when the user retries', async () => {
    const file = makeFile(bytes(1500));
    server.completeFailures = [{ status: 507, body: { error: 'Temporary upload storage is full. Retry later.' } }];
    await expect(uploadResumableFileWithProgress(file)).rejects.toThrow('Temporary upload storage is full');
    const sent = server.patches.length;
    await expect(uploadResumableFileWithProgress(file)).resolves.toMatchObject({ status: 'pending', upload_id: 101 });
    expect(server.created).toHaveLength(1);
    expect(server.patches).toHaveLength(sent);
  });

  it('does not start another upload when a completion was ambiguous and the receipt has expired', async () => {
    const file = makeFile(bytes(1500));
    server.completeFailures = [{ status: 'network' }];
    await expect(uploadResumableFileWithProgress(file)).rejects.toThrow('Unable to confirm completion');
    server.fetch.mockResolvedValueOnce(server.json({ error: 'expired' }, 410));
    await expect(uploadResumableFileWithProgress(file)).rejects.toThrow('may have completed');
    expect(server.created).toHaveLength(1);
  });

  it('turns a repeated completion, which returns the receipt, into a pending job', async () => {
    server.completeFailures = [{
      status: 202,
      body: { upload_id: 'receipt-1', status: 'completed', offset: 1500, size_bytes: 1500, chunk_max_bytes: 1024, job_id: 9, task_id: 'task-9' },
    }];
    await expect(uploadResumableFileWithProgress(makeFile(bytes(1500)))).resolves.toMatchObject({ status: 'pending', upload_id: 9, task_id: 'task-9' });
  });

  it('reports a checksum mismatch and lets the same receipt be resent', async () => {
    const content = bytes(2048);
    const file = makeFile(content);
    // Corrupt the first chunk on the server side.
    server.onPatch = start => {
      if (start === 0) server.onPatch = undefined;
    };
    const originalPatch = server.patch.bind(server);
    let corrupt = true;
    server.patch = (id, start, data) => {
      if (corrupt && start === 0) {
        corrupt = false;
        return originalPatch(id, start, new Uint8Array(data.length).fill(7));
      }
      return originalPatch(id, start, data);
    };
    await expect(uploadResumableFileWithProgress(file)).rejects.toMatchObject({ status: 409 });
    const result = await uploadResumableFileWithProgress(file);
    expect(result).toMatchObject({ status: 'pending' });
    expect(server.created).toHaveLength(1);
    expect(Array.from(server.receipts.get('receipt-1')!.bytes)).toEqual(Array.from(content));
  });

  it('pausing aborts requests in flight and sends nothing more', async () => {
    const controller = new AbortController();
    server.latency = 20;
    const upload = uploadResumableFileWithProgress(makeFile(bytes(16 * 1024)), { signal: controller.signal });
    await new Promise(resolve => setTimeout(resolve, 5));
    controller.abort();
    await expect(upload).rejects.toMatchObject({ name: 'AbortError' });
    const sent = server.patches.length;
    await new Promise(resolve => setTimeout(resolve, 60));
    expect(server.patches.length).toBe(sent);
    expect(server.inFlight).toBe(0);
  });

  it('shares one in-flight budget across files', async () => {
    server.latency = 5;
    await Promise.all([uploadResumableFileWithProgress(makeFile(bytes(8192, 3))), uploadResumableFileWithProgress(makeFile(bytes(8192, 4)))]);
    expect(server.peak).toBeLessThanOrEqual(3);
  });

  it('reports speed and time left', async () => {
    const stats: { sentBytes: number; totalBytes: number }[] = [];
    await uploadResumableFileWithProgress(makeFile(bytes(4096)), { onStats: value => stats.push(value) });
    expect(last(stats)).toMatchObject({ sentBytes: 4096, totalBytes: 4096 });
  });

  it('lists and discards unfinished uploads', async () => {
    server.chunkFailures = [{ status: 400 }];
    await expect(uploadResumableFileWithProgress(makeFile(bytes(3000), 'draft.bin'))).rejects.toThrow();
    const unfinished = await listUnfinishedUploads();
    expect(unfinished).toMatchObject([{ upload_id: 'receipt-1', filename: 'draft.bin', size_bytes: 3000 }]);
    await discardUnfinishedUpload('receipt-1');
    expect(savedResumeRecords('owner@example.test')).toHaveLength(0);
    expect(await listUnfinishedUploads()).toEqual([]);
  });
});

describe('Duplicate pre-check', () => {
  it('asks before uploading a small file and skips the upload when the account already stores it', async () => {
    setUploadAccount('owner@example.test', undefined, { dedupCheck: true });
    const content = bytes(1000);
    server.dedupAnswers[await sha256(content)] = 'existing-file';
    const result = await uploadResumableFileWithProgress(makeFile(content));
    expect(result).toMatchObject({ status: 'success', existing_file_id: 'existing-file' });
    expect(server.dedupChecks).toEqual([{ sha256: await sha256(content), size_bytes: 1000 }]);
    expect(server.created).toHaveLength(0);
  });

  it('uploads normally when the check finds nothing or is disabled', async () => {
    setUploadAccount('owner@example.test', undefined, { dedupCheck: true });
    await uploadResumableFileWithProgress(makeFile(bytes(1000)));
    expect(server.dedupChecks).toHaveLength(1);
    expect(server.created).toHaveLength(1);
    setUploadAccount('owner@example.test');
    await uploadResumableFileWithProgress(makeFile(bytes(1000, 9)));
    expect(server.dedupChecks).toHaveLength(1);
  });

  it('never pre-hashes large files', async () => {
    setUploadAccount('owner@example.test', undefined, { dedupCheck: true });
    const big = new File([new Uint8Array(DEDUP_PRECHECK_MAX_BYTES + 1)], 'big.bin');
    const controller = new AbortController();
    server.fetch.mockImplementationOnce(async () => {
      controller.abort();
      throw new DOMException('Upload canceled.', 'AbortError');
    });
    await expect(uploadResumableFileWithProgress(big, { signal: controller.signal })).rejects.toThrow();
    expect(server.dedupChecks).toHaveLength(0);
  });
});
