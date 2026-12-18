// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { apiRequest, setUploadAccount, uploadResumableFileWithProgress } from '@/lib/api';

type ChunkOutcome = number | 'network';
let outcomes: ChunkOutcome[];
let patches: number;
let sequence = 0;
let file: File;
let receipt: Record<string, unknown>;
let fetchMock: ReturnType<typeof vi.fn>;
function json(value: unknown, status = 200) { return new Response(JSON.stringify(value), { status, headers: { 'Content-Type': 'application/json' } }); }
function head(offset = 0, status = 'receiving', extra: Record<string, string> = {}) {
  return new Response(null, { status: 204, headers: { 'Upload-Offset': String(offset), 'Upload-Length': '3', 'Upload-Status': status, 'Upload-Chunk-Max-Bytes': '8', ...extra } });
}
class MockChunkRequest extends EventTarget {
  upload = new EventTarget();
  status = 200;
  responseText = '';
  withCredentials = false;
  onload: (() => void) | null = null;
  onerror: (() => void) | null = null;
  onabort: (() => void) | null = null;
  open() { /* No live network. */ }
  setRequestHeader() { /* Observed via server responses. */ }
  abort() { this.onabort?.(); }
  send() {
    patches++;
    const outcome = outcomes.shift() ?? 200;
    queueMicrotask(() => {
      if (outcome === 'network') this.onerror?.();
      else { this.status = outcome; this.responseText = JSON.stringify(outcome < 300 ? { ...receipt, offset: 3 } : { error: 'Chunk rejected' }); this.onload?.(); }
      this.dispatchEvent(new Event('loadend'));
    });
  }
}
beforeEach(() => {
  outcomes = []; patches = 0; sessionStorage.clear();
  sequence++;
  file = new File(['abc'], `receipt-case-${sequence}.txt`, { lastModified: 100 });
  receipt = { upload_id: `receipt-${sequence}`, status: 'receiving', offset: 0, size_bytes: 3, chunk_max_bytes: 8, expires_at: '2099-01-01' };
  setUploadAccount('owner@example.test');
  fetchMock = vi.fn();
  vi.stubGlobal('fetch', fetchMock);
  vi.stubGlobal('XMLHttpRequest', MockChunkRequest);
});
afterEach(() => { setUploadAccount(null); vi.unstubAllGlobals(); });

describe('Resumable upload safety', () => {
  it('rejects a file above the deployment limit before reading it or opening a receipt', async () => {
    setUploadAccount('owner@example.test', 2);
    const slice = vi.spyOn(file, 'slice');

    await expect(uploadResumableFileWithProgress(file)).rejects.toThrow('1 byte and 2 bytes');
    expect(slice).not.toHaveBeenCalled();
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it('stops on a permanent chunk rejection and retains its receipt', async () => {
    outcomes = [413]; fetchMock.mockResolvedValue(json(receipt, 201));
    await expect(uploadResumableFileWithProgress(file)).rejects.toMatchObject({ status: 413 });
    expect(patches).toBe(1);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(Object.keys(sessionStorage).some(key => key.includes('v3:owner%40example.test:'))).toBe(true);
  });
  it('bounds repeated network failures when the durable offset does not advance', async () => {
    outcomes = ['network', 'network', 'network'];
    fetchMock.mockImplementation(async (_url, options) => options?.method === 'HEAD' ? head() : json(receipt, 201));
    await expect(uploadResumableFileWithProgress(file)).rejects.toThrow('saved position');
    expect(patches).toBe(3);
    expect(fetchMock.mock.calls.filter(call => call[1]?.method === 'POST')).toHaveLength(1);
    expect(fetchMock.mock.calls.filter(call => call[1]?.method === 'HEAD')).toHaveLength(3);
  });
  it('preserves a saved receipt on HEAD 401 instead of creating another upload', async () => {
    outcomes = [400]; fetchMock.mockResolvedValueOnce(json(receipt, 201)).mockResolvedValueOnce(new Response(null, { status: 401 }));
    await expect(uploadResumableFileWithProgress(file)).rejects.toMatchObject({ status: 400 });
    await expect(uploadResumableFileWithProgress(file)).rejects.toMatchObject({ status: 401 });
    expect(fetchMock.mock.calls.filter(call => call[1]?.method === 'POST')).toHaveLength(1);
    expect(patches).toBe(1);
  });
  it('recovers the exact existing job when a completion response is lost', async () => {
    fetchMock.mockImplementation(async (url, options) => {
      if (String(url).endsWith('/complete/')) throw new TypeError('Connection closed');
      if (options?.method === 'HEAD') return head(3, 'completed', { 'Upload-Task-Id': 'existing-task', 'Upload-Job-Id': '42' });
      return json(receipt, 201);
    });
    const result = await uploadResumableFileWithProgress<{ status: string }>(file);
    expect(result).toMatchObject({ status: 'pending', task_id: 'existing-task', upload_id: 42 });
    expect(patches).toBe(1);
    expect(fetchMock.mock.calls.filter(call => String(call[0]).endsWith('/complete/'))).toHaveLength(1);
    expect(sessionStorage.length).toBe(0);
  });
  it('retries the same full finalizing receipt after an interrupted completion', async () => {
    fetchMock
      .mockResolvedValueOnce(json(receipt, 201))
      .mockRejectedValueOnce(new TypeError('Connection closed'))
      .mockResolvedValueOnce(head(3, 'finalizing'))
      .mockResolvedValueOnce(head(3, 'finalizing'))
      .mockResolvedValueOnce(json({ ...receipt, status: 'completed', offset: 3, job_id: 42, task_id: 'task-42' }, 202));
    await expect(uploadResumableFileWithProgress(file)).rejects.toThrow('Unable to confirm completion');
    await expect(uploadResumableFileWithProgress(file)).resolves.toMatchObject({ status: 'pending', task_id: 'task-42', upload_id: 42 });
    expect(fetchMock.mock.calls.filter(call => String(call[0]).endsWith('/complete/'))).toHaveLength(2);
    expect(fetchMock.mock.calls.filter(call => String(call[0]) === '/files/upload/resumable/')).toHaveLength(1);
    expect(patches).toBe(1);
    expect(sessionStorage.length).toBe(0);
  });
  it('reports disk pressure and completes the same receipt when the user retries', async () => {
    fetchMock
      .mockResolvedValueOnce(json(receipt, 201))
      .mockResolvedValueOnce(json({ error: 'Temporary upload storage is full. Retry later.' }, 507))
      .mockResolvedValueOnce(head(3, 'receiving'))
      .mockResolvedValueOnce(head(3, 'receiving'))
      .mockResolvedValueOnce(json({ status: 'pending', upload_id: 9, task_id: 'task-9' }, 202));
    await expect(uploadResumableFileWithProgress(file)).rejects.toThrow('Temporary upload storage is full');
    await expect(uploadResumableFileWithProgress(file)).resolves.toMatchObject({ status: 'pending', task_id: 'task-9', upload_id: 9 });
    expect(fetchMock.mock.calls.filter(call => String(call[0]).endsWith('/complete/'))).toHaveLength(2);
    expect(fetchMock.mock.calls.filter(call => String(call[0]) === '/files/upload/resumable/')).toHaveLength(1);
    expect(patches).toBe(1);
  });
  it('normalizes the repeat-completion receipt contract into a pending job', async () => {
    fetchMock.mockResolvedValueOnce(json(receipt, 201)).mockResolvedValueOnce(json({ ...receipt, status: 'completed', offset: 3, job_id: 9, task_id: 'task-9' }, 202));
    await expect(uploadResumableFileWithProgress(file)).resolves.toMatchObject({ status: 'pending', upload_id: 9, task_id: 'task-9' });
  });
  it('does not start another upload after ambiguous completion and an expired receipt', async () => {
    fetchMock.mockResolvedValueOnce(json(receipt, 201)).mockRejectedValueOnce(new TypeError('Disconnected')).mockRejectedValueOnce(new TypeError('Disconnected')).mockResolvedValueOnce(new Response(null, { status: 410 }));
    await expect(uploadResumableFileWithProgress(file)).rejects.toThrow();
    await expect(uploadResumableFileWithProgress(file)).rejects.toThrow('may have completed');
    expect(fetchMock.mock.calls.filter(call => call[1]?.method === 'POST')).toHaveLength(2);
    expect(patches).toBe(1);
  });
  it('separates receipt caches by authenticated account', async () => {
    outcomes = [400, 400]; fetchMock.mockImplementation(async () => json(receipt, 201));
    await expect(uploadResumableFileWithProgress(file)).rejects.toThrow();
    setUploadAccount('other@example.test');
    await expect(uploadResumableFileWithProgress(file)).rejects.toThrow();
    expect(fetchMock.mock.calls.every(call => call[1]?.method === 'POST')).toBe(true);
    expect(Object.keys(sessionStorage).filter(key => key.includes(':v3:'))).toHaveLength(2);
  });
});

it('separates different contents with identical file metadata', async () => {
  outcomes = [400, 400];
  fetchMock.mockImplementation(async () => json(receipt, 201));
  const different = new File(['xyz'], file.name, { lastModified: file.lastModified });
  await expect(uploadResumableFileWithProgress(file)).rejects.toThrow();
  await expect(uploadResumableFileWithProgress(different)).rejects.toThrow();
  expect(fetchMock.mock.calls.map(call => call[1].method)).toEqual(['POST', 'POST']);
});

it('rejects successful HTML returned for a JSON mutation', async () => {
  fetchMock.mockResolvedValue(new Response('<html>Login</html>', { headers: { 'Content-Type': 'text/html' } }));
  await expect(apiRequest('/api-key/delete/', { method: 'POST' })).rejects.toThrow('JSON');
});
