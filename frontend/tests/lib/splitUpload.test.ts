// @vitest-environment jsdom
/** Stage 2: browser uploads of files stored in parts (split receipts). */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { takeWindowPiece, type ByteRange } from '@/lib/adaptiveUpload';
import { setUploadAccount } from '@/lib/api';
import { resetUploadBudget, setUploadBackoffScale, uploadResumableFileWithProgress } from '@/lib/resumableUpload';
import { FakeUploadServer, bytes, sha256, type FakeReceipt } from './fakeUploadServer';

// Treat files above 100 bytes as "larger than one Telegram message".
vi.mock('@/lib/api', async importOriginal => ({ ...(await importOriginal<typeof import('@/lib/api')>()), SINGLE_MESSAGE_MAX_BYTES: 100 }));

/**
 * A server that grants split receipts and refuses chunks beyond its part
 * window (429 part_window_full). Its "workers" store fully received parts in
 * order whenever the client reads the receipt, so the window moves only
 * while the client waits.
 */
type BaseReceipt = ReturnType<FakeUploadServer['receipt']>;

class SplitServer extends FakeUploadServer {
  partSize = 64;
  window = 1;
  stored = new Map<string, number>();
  refused = 0;
  polls = 0;
  maxEnd = 0;

  constructor() {
    super();
    const base = this.fetch.getMockImplementation()!;
    this.fetch.mockImplementation(async (input: RequestInfo | URL, init: RequestInit = {}) => {
      const url = String(input);
      const method = (init.method || 'GET').toUpperCase();
      if (url === '/files/upload/resumable/' && method === 'POST') {
        const response = await base(input, init);
        const body = JSON.parse(String(init.body));
        const record = this.receipts.get(`receipt-${this.receipts.size}`)!;
        if (body.split === true) (record as { mode: string }).mode = 'split';
        return this.json(this.receipt(record), response.status);
      }
      const match = url.match(/^\/files\/upload\/resumable\/([^/]+)\/(complete\/)?$/);
      const record = match && this.receipts.get(decodeURIComponent(match[1]));
      if (record && (record.mode as string) === 'split') {
        if (match![2] && method === 'POST') {
          const body = init.body ? JSON.parse(String(init.body)) : {};
          this.completions.push({ id: record.id, sha256: body.sha256 });
          if (body.sha256 !== (await sha256(record.bytes))) {
            record.status = 'failed' as FakeReceipt['status'];
            return this.json({ ...this.receipt(record), code: 'checksum_mismatch', error: 'mismatch' }, 409);
          }
          record.status = 'finalizing';
          return this.json(this.receipt(record), 202);
        }
        if (method === 'GET') {
          this.storeReady(record);
          if (record.status === 'finalizing' && ++this.polls >= 2) record.status = 'completed';
          return this.json(this.receipt(record));
        }
      }
      return base(input, init);
    });
  }

  received(record: FakeReceipt, start: number, end: number) {
    let cursor = start;
    for (const [s, e] of [...record.ranges].sort((a, b) => a[0] - b[0])) if (s <= cursor && cursor < e) cursor = e;
    return cursor >= end;
  }

  storeReady(record: FakeReceipt) {
    let stored = this.stored.get(record.id) ?? 0;
    while (stored * this.partSize < record.size && this.received(record, stored * this.partSize, Math.min(record.size, (stored + 1) * this.partSize)))
      stored++;
    this.stored.set(record.id, stored);
  }

  windowEnd(record: FakeReceipt) {
    return Math.min(record.size, ((this.stored.get(record.id) ?? 0) + this.window) * this.partSize);
  }

  receipt(record: FakeReceipt): BaseReceipt {
    const value = super.receipt(record);
    if ((record.mode as string) !== 'split') return value;
    const ranges = [...record.ranges].sort((a, b) => a[0] - b[0]);
    return {
      ...value,
      task_id: null,
      job_id: null,
      chunk_mode: 'split',
      received_ranges: ranges,
      received_bytes: ranges.reduce((t, [s, e]) => t + e - s, 0),
      part_size: this.partSize,
      part_window: this.window,
      window_end: this.windowEnd(record),
      parts_stored: this.stored.get(record.id) ?? 0,
      parts_failed: 0,
      ...(record.status === 'completed' ? { file_id: 'tsp_ready' } : {}),
    } as unknown as BaseReceipt;
  }

  patch(id: string, start: number, data: Uint8Array): [number | 'network', Record<string, unknown>, Record<string, string>] {
    const record = this.receipts.get(id)!;
    if ((record.mode as string) === 'split') {
      const end = start + data.byteLength;
      this.maxEnd = Math.max(this.maxEnd, end);
      if (end > this.windowEnd(record) && !this.received(record, start, end)) {
        this.refused++;
        return [429, { ...this.receipt(record), code: 'part_window_full', error: 'busy' }, { 'Retry-After': '0' }];
      }
      (record as { mode: string }).mode = 'parallel';
      let result: [number | 'network', Record<string, unknown>, Record<string, string>];
      try {
        result = super.patch(id, start, data);
      } finally {
        (record as { mode: string }).mode = 'split';
      }
      // Answer with the split receipt (window_end included), as the server does.
      const [status, body, headers] = result;
      return [status, { ...body, ...this.receipt(record) }, headers];
    }
    return super.patch(id, start, data);
  }
}

let server: SplitServer;
let sequence = 0;
const makeFile = (content: Uint8Array) => new File([content as BlobPart], `split-${++sequence}.bin`, { lastModified: 1000 });

beforeEach(() => {
  localStorage.clear();
  sessionStorage.clear();
  resetUploadBudget();
  setUploadBackoffScale(0.001);
  server = new SplitServer().install() as SplitServer;
  server.chunkMax = 16;
  setUploadAccount('owner@example.test', 10 * 1024 ** 3, { split: true });
});
afterEach(() => {
  setUploadAccount(null);
  setUploadBackoffScale(1);
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe('Split window scheduler', () => {
  it('[INV-PRT-006] matches the Python SDK window golden trace exactly', () => {
    // Same steps and expected pieces as sdk/python/tests/test_split_upload.py.
    const steps: [number | null, number][] = [
      [128, 50], [128, 50], [128, 50], [128, 50], [192, 50], [192, 50], [null, 100], [null, 100], [null, 100],
    ];
    let missing: ByteRange[] = [[0, 40], [40, 300]];
    const pieces = steps.map(([windowEnd, chunk]) => {
      const next = takeWindowPiece(missing, windowEnd, chunk);
      missing = next.remaining;
      return next.piece;
    });
    expect(pieces).toEqual([[0, 40], [40, 90], [90, 128], null, [128, 178], [178, 192], [192, 292], [292, 300], null]);
  });
});

describe('Browser split upload', () => {
  it('[INV-PRT-006] asks for parts above one message, stays inside the window and returns the ready file', async () => {
    const content = bytes(5 * 64 + 9);
    const result = await uploadResumableFileWithProgress(makeFile(content));
    expect(result).toMatchObject({ status: 'success', file_id: 'tsp_ready' });
    expect(server.created[0]).toMatchObject({ parallel: true, split: true });
    expect(server.refused).toBe(0);
    const record = server.receipts.get('receipt-1')!;
    expect(Array.from(record.bytes)).toEqual(Array.from(content));
    expect(server.completions).toEqual([{ id: 'receipt-1', sha256: await sha256(content) }]);
    expect(localStorage.length).toBe(0);
  });

  it('[INV-PRT-006] waits out window refusals instead of failing', async () => {
    const content = bytes(4 * 64);
    server.window = 1;
    const original = server.receipt.bind(server);
    // The first receipts advertise no window, so the client meets refusals.
    let lies = 6;
    server.partSize = 16;
    server.receipt = (record: FakeReceipt) => {
      const value = original(record);
      if (lies-- <= 0) return value;
      const rest: Record<string, unknown> = { ...value };
      delete rest.window_end;
      return rest as unknown as BaseReceipt;
    };
    const result = await uploadResumableFileWithProgress(makeFile(content));
    expect(result).toMatchObject({ status: 'success', file_id: 'tsp_ready' });
    expect(server.refused).toBeGreaterThan(0);
  });

  it('keeps files of one message on the existing protocol', async () => {
    const content = bytes(90);
    const result = await uploadResumableFileWithProgress(makeFile(content));
    expect(result).toMatchObject({ status: 'pending' });
    expect(server.created[0]).not.toHaveProperty('split');
  });

  it('does not ask for parts when the server has split uploads off', async () => {
    setUploadAccount('owner@example.test', 10 * 1024 ** 3, { split: false });
    const result = await uploadResumableFileWithProgress(makeFile(bytes(200)));
    expect(result).toMatchObject({ status: 'pending' });
    expect(server.created[0]).not.toHaveProperty('split');
  });
});
