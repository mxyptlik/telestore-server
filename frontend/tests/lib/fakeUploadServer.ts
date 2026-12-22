/**
 * In-memory model of TeleStore's resumable upload endpoints for browser tests:
 * fetch (create/read/complete/list/discard) and XMLHttpRequest (chunk PATCH).
 */
import { sha256 as digest } from 'hash-wasm';
import { vi } from 'vitest';

export type FakeReceipt = {
  id: string;
  filename: string;
  size: number;
  mode: 'parallel' | 'sequential';
  bytes: Uint8Array;
  ranges: [number, number][];
  status: 'receiving' | 'finalizing' | 'completed' | 'expired';
  jobId: number | null;
};

type Failure = { status: number | 'network'; headers?: Record<string, string>; body?: Record<string, unknown> };

export function sha256(bytes: Uint8Array): Promise<string> {
  return digest(bytes);
}

function merge(ranges: [number, number][]) {
  const out: [number, number][] = [];
  for (const [s, e] of [...ranges].sort((a, b) => a[0] - b[0])) {
    const last = out[out.length - 1];
    if (last && s <= last[1]) last[1] = Math.max(last[1], e);
    else out.push([s, e]);
  }
  return out;
}

export class FakeUploadServer {
  parallel = true;
  chunkMax = 1024;
  maxParallel = 3;
  /** Delay before a chunk is acknowledged (ms); lets requests overlap. */
  latency = 2;
  receipts = new Map<string, FakeReceipt>();
  patches: { id: string; start: number; length: number }[] = [];
  created: Record<string, unknown>[] = [];
  completions: { id: string; sha256?: string }[] = [];
  chunkFailures: Failure[] = [];
  completeFailures: (Failure | 'lost')[] = [];
  dedupAnswers: Record<string, string> = {};
  dedupChecks: Record<string, unknown>[] = [];
  inFlight = 0;
  peak = 0;
  beforeSend?: () => void;
  onPatch?: (start: number) => void;
  private sequence = 0;

  receipt(record: FakeReceipt) {
    const ranges = merge(record.ranges);
    const offset = ranges[0]?.[0] === 0 ? ranges[0][1] : 0;
    return {
      upload_id: record.id,
      status: record.status,
      offset: record.jobId ? record.size : offset,
      size_bytes: record.size,
      chunk_max_bytes: this.chunkMax,
      expires_at: '2099-01-01T00:00:00Z',
      task_id: record.jobId ? `task-${record.jobId}` : null,
      job_id: record.jobId,
      supports_parallel_chunks: this.parallel,
      max_parallel_chunks: this.maxParallel,
      chunk_mode: record.mode,
      ...(record.mode === 'parallel' ? { received_ranges: ranges, received_bytes: ranges.reduce((t, [s, e]) => t + e - s, 0) } : {}),
    };
  }

  json(value: unknown, status = 200) {
    return new Response(JSON.stringify(value), { status, headers: { 'Content-Type': 'application/json' } });
  }

  fetch = vi.fn(async (input: RequestInfo | URL, init: RequestInit = {}) => {
    const url = String(input);
    const method = (init.method || 'GET').toUpperCase();
    if (url === '/files/upload/dedup-check/' && method === 'POST') {
      const body = JSON.parse(String(init.body));
      this.dedupChecks.push(body);
      const fileId = this.dedupAnswers[body.sha256];
      return this.json(fileId ? { exists: true, file_id: fileId } : { exists: false });
    }
    if (url === '/files/upload/resumable/' && method === 'POST') {
      const body = JSON.parse(String(init.body));
      this.created.push(body);
      const id = `receipt-${++this.sequence}`;
      const record: FakeReceipt = {
        id,
        filename: body.filename,
        size: body.size_bytes,
        mode: body.parallel === true && this.parallel ? 'parallel' : 'sequential',
        bytes: new Uint8Array(body.size_bytes),
        ranges: [],
        status: 'receiving',
        jobId: null,
      };
      this.receipts.set(id, record);
      return this.json(this.receipt(record), 201);
    }
    if (url === '/files/upload/resumable/' && method === 'GET') {
      const receipts = Array.from(this.receipts.values())
        .filter(record => record.status === 'receiving' && !record.jobId)
        .map(record => ({ upload_id: record.id, filename: record.filename, size_bytes: record.size, received_bytes: merge(record.ranges).reduce((t, [s, e]) => t + e - s, 0), expires_at: '2099-01-01T00:00:00Z' }));
      return this.json({ status: 'success', receipts });
    }
    const match = url.match(/^\/files\/upload\/resumable\/([^/]+)\/(complete\/)?$/);
    const record = match && this.receipts.get(decodeURIComponent(match[1]));
    if (!record) return this.json({ error: 'Upload receipt not found' }, 404);
    if (match[2] && method === 'POST') {
      const body = init.body ? JSON.parse(String(init.body)) : {};
      this.completions.push({ id: record.id, sha256: body.sha256 });
      const failure = this.completeFailures.shift();
      if (failure === 'lost') {
        this.finalize(record);
        throw new TypeError('Connection closed');
      }
      if (failure) {
        if (failure.status === 'network') throw new TypeError('Connection closed');
        return this.json(failure.body || {}, failure.status);
      }
      if (merge(record.ranges)[0]?.[1] !== record.size || merge(record.ranges).length !== 1)
        return this.json({ ...this.receipt(record), error: 'Upload is incomplete.', code: 'incomplete' }, 409);
      if (body.sha256 && body.sha256 !== (await sha256(record.bytes))) {
        record.ranges = [];
        return this.json({ ...this.receipt(record), code: 'checksum_mismatch', error: 'Uploaded bytes did not match.' }, 409);
      }
      this.finalize(record);
      return this.json({ status: 'pending', task_id: `task-${record.jobId}`, upload_id: record.jobId, message: 'Upload staged and processing' }, 202);
    }
    if (method === 'GET') return this.json(this.receipt(record));
    if (method === 'DELETE') {
      record.status = 'expired';
      return new Response(null, { status: 204 });
    }
    return this.json({ error: 'unexpected' }, 405);
  });

  finalize(record: FakeReceipt) {
    record.status = 'completed';
    record.jobId = 100 + Number(record.id.split('-')[1]);
  }

  /** Handle one chunk; returns [status, body, headers]. */
  patch(id: string, start: number, data: Uint8Array): [number | 'network', Record<string, unknown>, Record<string, string>] {
    const record = this.receipts.get(id);
    if (!record) return [404, { error: 'not found' }, {}];
    this.patches.push({ id, start, length: data.byteLength });
    this.onPatch?.(start);
    const failure = this.chunkFailures.shift();
    if (failure) return [failure.status, failure.body || { error: 'failed' }, failure.headers || {}];
    if (record.status !== 'receiving' || record.jobId) return [409, { ...this.receipt(record), code: 'not_receiving' }, {}];
    if (data.byteLength > this.chunkMax) return [400, { error: 'Invalid or oversized upload chunk' }, {}];
    const end = start + data.byteLength;
    if (end > record.size) return [413, { error: 'Chunk exceeds declared upload size' }, {}];
    const ranges = merge(record.ranges);
    if (record.mode === 'sequential') {
      const offset = ranges[0]?.[0] === 0 ? ranges[0][1] : 0;
      if (start !== offset) return [409, this.receipt(record), {}];
    } else {
      if (ranges.some(([s, e]) => s <= start && end <= e)) return [200, { ...this.receipt(record), chunk: 'duplicate' }, {}];
      if (ranges.some(([s, e]) => s < end && start < e)) return [409, { ...this.receipt(record), code: 'range_conflict' }, {}];
    }
    record.bytes.set(data, start);
    record.ranges.push([start, end]);
    return [200, this.receipt(record), {}];
  }

  install() {
    // eslint-disable-next-line @typescript-eslint/no-this-alias
    const server = this;
    class FakeXHR {
      upload = { addEventListener: () => undefined };
      status = 0;
      responseText = '';
      timeout = 0;
      withCredentials = false;
      onload: (() => void) | null = null;
      onerror: (() => void) | null = null;
      onabort: (() => void) | null = null;
      ontimeout: (() => void) | null = null;
      private url = '';
      private headers: Record<string, string> = {};
      private responseHeaders: Record<string, string> = {};
      private done = false;
      open(_method: string, url: string) {
        this.url = url;
      }
      setRequestHeader(name: string, value: string) {
        this.headers[name] = value;
      }
      getResponseHeader(name: string) {
        return this.responseHeaders[name] ?? null;
      }
      abort() {
        if (this.done) return;
        this.done = true;
        server.inFlight--;
        this.onabort?.();
      }
      send(body: ArrayBuffer) {
        server.inFlight++;
        server.peak = Math.max(server.peak, server.inFlight);
        server.beforeSend?.();
        const id = decodeURIComponent(this.url.split('/').filter(Boolean).pop() as string);
        const start = Number(this.headers['Upload-Offset']);
        setTimeout(() => {
          if (this.done) return;
          this.done = true;
          server.inFlight--;
          const [status, payload, headers] = server.patch(id, start, new Uint8Array(body));
          if (status === 'network') return this.onerror?.();
          this.status = status;
          this.responseHeaders = headers;
          this.responseText = JSON.stringify(payload);
          this.onload?.();
        }, server.latency);
      }
    }
    vi.stubGlobal('fetch', this.fetch);
    vi.stubGlobal('XMLHttpRequest', FakeXHR);
    return this;
  }
}

export function bytes(length: number, seed = 1) {
  const out = new Uint8Array(length);
  let state = seed;
  for (let i = 0; i < length; i++) {
    state = (state * 1103515245 + 12345) & 0x7fffffff;
    out[i] = state & 0xff;
  }
  return out;
}
