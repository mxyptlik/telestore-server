/**
 * Browser resumable uploads.
 *
 * - Starts sending immediately: the SHA-256 is computed incrementally while
 *   chunks are read (hash-wasm), and sent at completion so the server can
 *   verify the assembled file. There is no whole-file pre-pass.
 * - Sends several chunks at once when the server negotiates a parallel
 *   receipt, with adaptive concurrency and chunk size (adaptiveUpload.ts).
 * - Remembers receipts in localStorage, keyed by account, name, size,
 *   last-modified time and a cheap head/tail probe, so choosing the same file
 *   again (even after a refresh) resumes from the bytes the server has.
 */
import { createSHA256, type IHasher } from 'hash-wasm';
import { AdaptiveController, parseRetryAfter, takeWindowPiece } from './adaptiveUpload';
import {
  apiRequest,
  currentUploadAccount,
  getCsrfToken,
  SINGLE_MESSAGE_MAX_BYTES,
  splitUploadsAvailable,
  uploadDedupCheckEnabled,
  uploadLimitBytes,
  type ApiErrorPayload,
  type ApiRequestError,
} from './api';

export type UploadStats = {
  sentBytes: number;
  totalBytes: number;
  /** Smoothed bytes per second, null until measured. */
  speed: number | null;
  /** Seconds left, null until measured. */
  eta: number | null;
  inFlight: number;
};

export type UploadOptions = {
  onProgress?: (percent: number) => void;
  onStats?: (stats: UploadStats) => void;
  signal?: AbortSignal;
  /** Upper bound for chunks in flight for this file (escape hatch). */
  maxParallel?: number;
};

export type ResumableUploadReceipt = {
  upload_id: string;
  status: 'receiving' | 'finalizing' | 'completed' | 'expired' | 'failed';
  offset: number;
  size_bytes: number;
  expires_at: string;
  chunk_max_bytes: number;
  task_id?: string | null;
  job_id?: number | null;
  supports_parallel_chunks?: boolean;
  max_parallel_chunks?: number;
  chunk_mode?: 'sequential' | 'parallel' | 'split';
  received_ranges?: [number, number][];
  received_bytes?: number;
  code?: string;
  /** Split receipts (Stage 2): the file is stored as several Telegram messages. */
  part_size?: number;
  part_window?: number;
  part_count?: number;
  /** First byte the server refuses right now; chunks must end at or before it. */
  window_end?: number;
  parts_stored?: number;
  parts_failed?: number;
  error_code?: string;
  /** Set once a split upload is completed. */
  file_id?: string;
};

export type ResumableUploadResult<T = unknown> = T & {
  upload_id?: number;
  task_id?: string;
  /** Present when the server already stored identical content for this account. */
  existing_file_id?: string;
};

export const RESUME_KEY_PREFIX = 'telestore:resumable:v4:';
/** Files at or below this size are hashed first so an identical stored copy can be found. */
export const DEDUP_PRECHECK_MAX_BYTES = 64 * 1024 * 1024;
const RESUME_TTL_MS = 2 * 24 * 60 * 60 * 1000;
const PROBE_BYTES = 64 * 1024;
const FALLBACK_CHUNK_BYTES = 8 * 1024 * 1024;
const MAX_CONSECUTIVE_FAILURES = 8;
const CHUNK_TIMEOUT_MS = 5 * 60 * 1000;

// Tests shorten real backoff waits with this factor.
let backoffScale = 1;
/** Test hook: scale backoff sleeps (1 = real time). */
export function setUploadBackoffScale(scale: number): void {
  backoffScale = scale;
}

// One budget for all uploads in this tab, so several files at once never
// exceed what the server advertises for a single upload.
let sharedBudget = 3;
let sharedInFlight = 0;
const budgetWaiters: (() => void)[] = [];
function setSharedBudget(value: number | undefined) {
  if (value && value > 0) sharedBudget = Math.min(6, Math.trunc(value));
}
function tryAcquire(): boolean {
  if (sharedInFlight >= sharedBudget) return false;
  sharedInFlight++;
  return true;
}
function releaseSlot() {
  sharedInFlight = Math.max(0, sharedInFlight - 1);
  budgetWaiters.splice(0).forEach(wake => wake());
}
/** Test hook: reset the per-tab chunk budget. */
export function resetUploadBudget(): void {
  sharedBudget = 3;
  sharedInFlight = 0;
  budgetWaiters.splice(0);
}

// ---------------------------------------------------------------------------
// Resume records (localStorage survives refreshes and closed tabs)
// ---------------------------------------------------------------------------
type ResumeRecord = { id: string; name: string; size: number; savedAt: number };
const memoryRecords = new Map<string, string>();
const probes = new WeakMap<File, string>();

function storageGet(key: string): string | null {
  try {
    return localStorage.getItem(key) ?? memoryRecords.get(key) ?? null;
  } catch {
    return memoryRecords.get(key) ?? null;
  }
}
function storageSet(key: string, value: string) {
  memoryRecords.set(key, value);
  try {
    localStorage.setItem(key, value);
  } catch {
    /* Tab memory still allows a safe retry. */
  }
}
function storageRemove(key: string) {
  memoryRecords.delete(key);
  try {
    localStorage.removeItem(key);
  } catch {
    /* Storage can be disabled by browser policy. */
  }
}
function loadRecord(key: string): ResumeRecord | null {
  const raw = storageGet(key);
  if (!raw) return null;
  try {
    const record = JSON.parse(raw) as ResumeRecord;
    if (typeof record?.id !== 'string' || !record.id || Date.now() - Number(record.savedAt) > RESUME_TTL_MS) {
      storageRemove(key);
      return null;
    }
    return record;
  } catch {
    storageRemove(key);
    return null;
  }
}

/** Resume records for an account, newest first (for "unfinished uploads" prompts). */
export function savedResumeRecords(account: string): ResumeRecord[] {
  const prefix = `${RESUME_KEY_PREFIX}${encodeURIComponent(account)}:`;
  const records: ResumeRecord[] = [];
  try {
    for (let index = 0; index < localStorage.length; index++) {
      const key = localStorage.key(index);
      if (!key?.startsWith(prefix) || key.endsWith(':finalizing')) continue;
      const record = loadRecord(key);
      if (record) records.push(record);
    }
  } catch {
    /* Unavailable storage means nothing to resume. */
  }
  return records.sort((a, b) => b.savedAt - a.savedAt);
}

/** Forget a receipt (for example after the owner discards it). */
export function forgetResumeRecord(receiptId: string): void {
  try {
    for (let index = localStorage.length - 1; index >= 0; index--) {
      const key = localStorage.key(index);
      if (!key?.startsWith(RESUME_KEY_PREFIX)) continue;
      if (loadRecord(key)?.id === receiptId) {
        storageRemove(key);
        storageRemove(`${key}:finalizing`);
      }
    }
  } catch {
    /* Nothing stored. */
  }
}

function hex(bytes: ArrayBuffer): string {
  return Array.from(new Uint8Array(bytes), byte => byte.toString(16).padStart(2, '0')).join('');
}

export async function readBlob(blob: Blob): Promise<ArrayBuffer> {
  if (typeof blob.arrayBuffer === 'function') return blob.arrayBuffer();
  return new Promise<ArrayBuffer>((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result as ArrayBuffer);
    reader.onerror = () => reject(reader.error);
    reader.readAsArrayBuffer(blob);
  });
}

/**
 * Cheap identity for resuming: name, size and mtime plus a hash of the first
 * and last 64 KiB. Different contents that still collide are caught by the
 * server's full SHA-256 check at completion.
 */
async function resumeProbe(file: File): Promise<string> {
  const existing = probes.get(file);
  if (existing) return existing;
  let probe: string;
  if (globalThis.crypto?.subtle) {
    const head = await readBlob(file.slice(0, PROBE_BYTES));
    const tail = file.size > PROBE_BYTES ? await readBlob(file.slice(Math.max(PROBE_BYTES, file.size - PROBE_BYTES))) : new ArrayBuffer(0);
    const joined = new Uint8Array(head.byteLength + tail.byteLength);
    joined.set(new Uint8Array(head), 0);
    joined.set(new Uint8Array(tail), head.byteLength);
    probe = hex(await crypto.subtle.digest('SHA-256', joined)).slice(0, 32);
  } else {
    // Insecure contexts: only the exact File object may resume its receipt.
    probe = hex(crypto.getRandomValues(new Uint8Array(16)).buffer);
  }
  probes.set(file, probe);
  return probe;
}

function resumeKey(account: string, file: File, probe: string) {
  return `${RESUME_KEY_PREFIX}${encodeURIComponent(account)}:${encodeURIComponent(file.name)}:${file.size}:${file.lastModified}:${probe}`;
}
function markFinalizing(key: string) {
  storageSet(`${key}:finalizing`, '1');
}
function completionWasRequested(key: string) {
  return storageGet(`${key}:finalizing`) === '1';
}
function clearRecord(key: string) {
  storageRemove(key);
  storageRemove(`${key}:finalizing`);
}

// ---------------------------------------------------------------------------
// HTTP helpers
// ---------------------------------------------------------------------------
function requestError(message: string, status?: number, payload?: ApiErrorPayload | null): ApiRequestError {
  const error: ApiRequestError = new Error(message);
  error.status = status;
  error.payload = payload ?? null;
  return error;
}
function abortError() {
  return new DOMException('Upload canceled.', 'AbortError');
}
function validateReceipt(receipt: ResumableUploadReceipt, size: number): void {
  if (
    !receipt ||
    typeof receipt.upload_id !== 'string' ||
    !receipt.upload_id ||
    !Number.isInteger(receipt.offset) ||
    receipt.offset < 0 ||
    receipt.offset > size ||
    receipt.size_bytes !== size
  ) {
    throw new Error('Upload receipt could not be verified. Try again after signing in.');
  }
}
async function readReceipt(receiptId: string, signal: AbortSignal): Promise<ResumableUploadReceipt> {
  const response = await fetch(`/files/upload/resumable/${encodeURIComponent(receiptId)}/`, {
    method: 'GET',
    credentials: 'include',
    headers: { Accept: 'application/json' },
    signal,
  });
  if (!response.ok)
    throw requestError(
      response.status === 401 || response.status === 403 ? 'Sign in to resume this upload.' : 'Unable to check the saved upload.',
      response.status
    );
  try {
    return (await response.json()) as ResumableUploadReceipt;
  } catch {
    throw new Error('Upload receipt could not be verified. Sign in and try again.');
  }
}
function sleep(ms: number, signal: AbortSignal) {
  return new Promise<void>((resolve, reject) => {
    if (signal.aborted) return reject(abortError());
    const timer = setTimeout(done, ms);
    function done() {
      signal.removeEventListener('abort', abort);
      resolve();
    }
    function abort() {
      clearTimeout(timer);
      reject(abortError());
    }
    signal.addEventListener('abort', abort, { once: true });
  });
}
function waitForSlot(signal: AbortSignal) {
  return new Promise<void>((resolve, reject) => {
    if (signal.aborted) return reject(abortError());
    const abort = () => reject(abortError());
    budgetWaiters.push(() => {
      signal.removeEventListener('abort', abort);
      resolve();
    });
    signal.addEventListener('abort', abort, { once: true });
  });
}

type ChunkOutcome = {
  status: number | 'network' | 'timeout' | 'aborted';
  payload: (ResumableUploadReceipt & ApiErrorPayload) | null;
  retryAfter: number | null;
  seconds: number;
};

function sendChunk(
  receiptId: string,
  start: number,
  data: ArrayBuffer,
  signal: AbortSignal,
  onLoaded: (loaded: number) => void
): Promise<ChunkOutcome> {
  return new Promise(resolve => {
    const began = performance.now();
    const finish = (status: ChunkOutcome['status'], xhr?: XMLHttpRequest) => {
      signal.removeEventListener('abort', onAbort);
      let payload: ChunkOutcome['payload'] = null;
      try {
        payload = xhr?.responseText ? JSON.parse(xhr.responseText) : null;
      } catch {
        payload = null;
      }
      const retryAfter = xhr && typeof xhr.getResponseHeader === 'function' ? parseRetryAfter(xhr.getResponseHeader('Retry-After')) : null;
      resolve({ status, payload, retryAfter, seconds: (performance.now() - began) / 1000 });
    };
    const xhr = new XMLHttpRequest();
    const onAbort = () => xhr.abort();
    xhr.open('PATCH', `/files/upload/resumable/${encodeURIComponent(receiptId)}/`);
    xhr.withCredentials = true;
    xhr.timeout = CHUNK_TIMEOUT_MS;
    xhr.setRequestHeader('Content-Type', 'application/offset+octet-stream');
    xhr.setRequestHeader('Upload-Offset', String(start));
    const csrfToken = getCsrfToken();
    if (csrfToken) xhr.setRequestHeader('X-CSRFToken', csrfToken);
    xhr.upload?.addEventListener?.('progress', event => {
      if (event.lengthComputable) onLoaded(event.loaded);
    });
    xhr.onerror = () => finish('network');
    xhr.ontimeout = () => finish('timeout');
    xhr.onabort = () => finish('aborted');
    xhr.onload = () => finish(xhr.status, xhr);
    if (signal.aborted) {
      finish('aborted');
      return;
    }
    signal.addEventListener('abort', onAbort, { once: true });
    xhr.send(data);
  });
}

// ---------------------------------------------------------------------------
// Range bookkeeping
// ---------------------------------------------------------------------------
type Range = [number, number];
function normalize(ranges: Range[] | undefined): Range[] {
  const sorted = (ranges || [])
    .filter(range => Array.isArray(range) && Number.isInteger(range[0]) && Number.isInteger(range[1]) && range[0] < range[1] && range[0] >= 0)
    .map(range => [range[0], range[1]] as Range)
    .sort((a, b) => a[0] - b[0]);
  const merged: Range[] = [];
  for (const [start, end] of sorted) {
    const last = merged[merged.length - 1];
    if (last && start <= last[1]) last[1] = Math.max(last[1], end);
    else merged.push([start, end]);
  }
  return merged;
}
function receivedRanges(receipt: ResumableUploadReceipt): Range[] {
  if (receipt.chunk_mode === 'parallel' || receipt.chunk_mode === 'split') return normalize(receipt.received_ranges);
  return receipt.offset > 0 ? [[0, receipt.offset]] : [];
}
function covered(ranges: Range[], start: number, end: number) {
  return ranges.some(([s, e]) => s <= start && end <= e);
}
function total(ranges: Range[]) {
  return ranges.reduce((sum, [s, e]) => sum + e - s, 0);
}

type Piece = { start: number; end: number; data: ArrayBuffer | null };

/**
 * Walks the file once, in order, hashing every byte exactly once. Pieces the
 * server already has are hashed but not sent. A retried or re-sent piece is
 * never hashed again.
 */
class FileCursor {
  position = 0;
  constructor(
    private readonly file: File,
    private readonly hasher: IHasher,
    private readonly checkActive: () => void
  ) {}

  async next(received: Range[], size: number, chunkSize: number): Promise<Piece | null> {
    while (this.position < size) {
      this.checkActive();
      const start = this.position;
      const inside = received.find(([s, e]) => s <= start && start < e);
      if (inside) {
        const end = Math.min(inside[1], start + 16 * 1024 * 1024);
        this.hasher.update(new Uint8Array(await readBlob(this.file.slice(start, end))));
        this.position = end;
        continue;
      }
      const boundary = received.find(([s]) => s > start)?.[0] ?? size;
      const end = Math.min(start + chunkSize, boundary, size);
      const data = await readBlob(this.file.slice(start, end));
      if (data.byteLength !== end - start) throw new Error('The file changed while it was being uploaded.');
      this.hasher.update(new Uint8Array(data));
      this.position = end;
      return { start, end, data };
    }
    return null;
  }
}

type TransferContext = {
  file: File;
  signal: AbortSignal;
  checkActive: () => void;
  options: UploadOptions;
};

type TransferResult = { kind: 'sent'; digest: string; receipt: ResumableUploadReceipt } | { kind: 'job'; receipt: ResumableUploadReceipt };

const INTERRUPTED = 'Upload connection is interrupted. Resume to continue from the saved position.';
/** How long a split upload waits for the server's part window, or for its parts to be stored. */
const SPLIT_STALL_MS = 15 * 60 * 1000;
/** How long chunks may wait while the account's other uploads use its share. */
const USER_BUSY_MS = 15 * 60 * 1000;

async function transfer(initial: ResumableUploadReceipt, context: TransferContext): Promise<TransferResult> {
  const { file, signal, checkActive, options } = context;
  const size = file.size;
  let receipt = initial;
  const split = receipt.chunk_mode === 'split';
  const parallel = receipt.chunk_mode === 'parallel' || split;
  const windowEndOf = (value: ResumableUploadReceipt) =>
    split && Number.isInteger(value.window_end) && (value.window_end as number) >= 0 ? (value.window_end as number) : null;
  let windowEnd = windowEndOf(receipt);
  let windowWait: number | null = null;
  let stallMark = { received: -1, since: Date.now() };
  if (parallel) setSharedBudget(receipt.max_parallel_chunks);
  const chunkMax = receipt.chunk_max_bytes > 0 ? receipt.chunk_max_bytes : FALLBACK_CHUNK_BYTES;
  const controller = new AdaptiveController({
    serverMaxParallel: parallel ? receipt.max_parallel_chunks ?? 1 : 1,
    maxParallel: parallel ? options.maxParallel ?? null : 1,
    chunkMaxBytes: parallel ? chunkMax : Math.min(chunkMax, FALLBACK_CHUNK_BYTES),
  });
  const hasher = await createSHA256();
  hasher.init();
  const cursor = new FileCursor(file, hasher, checkActive);
  let received = receivedRanges(receipt);
  let retry: Piece[] = [];
  const inflight = new Map<Piece, { promise: Promise<[Piece, ChunkOutcome]>; loaded: number }>();
  let failures = 0;
  let lastProgress = Date.now();
  let refreshes = 0;

  const report = () => {
    const sent = Math.min(size, total(received) + Array.from(inflight.values()).reduce((sum, item) => sum + item.loaded, 0));
    controller.recordProgress(sent);
    options.onProgress?.(Math.min(100, Math.round((sent / size) * 100)));
    options.onStats?.({ sentBytes: sent, totalBytes: size, speed: controller.speed ?? controller.throughput, eta: controller.eta(size - sent), inFlight: inflight.size });
  };
  /** Bytes behind the cursor the server no longer has (or never confirmed) are re-sent unhashed. */
  const requeueGaps = () => {
    const pending = normalize([...retry, ...inflight.keys()].map(piece => [piece.start, piece.end] as Range));
    const known = normalize([...received, ...pending]);
    let position = 0;
    const gaps: Range[] = [];
    for (const [s, e] of known) {
      if (s > position) gaps.push([position, Math.min(s, cursor.position)]);
      position = Math.max(position, e);
    }
    if (position < cursor.position) gaps.push([position, cursor.position]);
    for (const [s, e] of gaps.filter(([s, e]) => s < e)) {
      for (let start = s; start < e; start += controller.chunkSize) retry.push({ start, end: Math.min(e, start + controller.chunkSize), data: null });
    }
    retry = retry.filter(piece => !covered(received, piece.start, piece.end)).sort((a, b) => a.start - b.start);
  };
  const refresh = async (): Promise<ResumableUploadReceipt | null> => {
    refreshes++;
    if (refreshes > 3) throw new Error(INTERRUPTED);
    const current = await readReceipt(receipt.upload_id, signal);
    validateReceipt(current, size);
    receipt = current;
    if (current.task_id) return current;
    if (current.status !== 'receiving') throw new Error('Storage confirmation is still in progress. Retry checks the existing upload.');
    received = receivedRanges(current);
    requeueGaps();
    return null;
  };
  const complete = () => {
    const merged = normalize(received);
    return merged.length === 1 && merged[0][0] === 0 && merged[0][1] === size;
  };

  report();
  try {
    for (;;) {
      checkActive();
      // Fill the pipeline, in file order.
      while (controller.delay() === 0 && inflight.size < controller.concurrency) {
        let piece = retry.shift() ?? null;
        if (piece && covered(received, piece.start, piece.end)) continue;
        if (!piece) {
          let chunkSize = controller.nextChunkSize();
          if (split) {
            // [INV-PRT-006] Lowest bytes first and never past the part window.
            const allowed = takeWindowPiece([[cursor.position, size]], windowEnd, chunkSize).piece;
            if (!allowed) break;
            chunkSize = allowed[1] - allowed[0];
          }
          piece = await cursor.next(received, size, chunkSize);
        }
        if (!piece) break;
        if (split && windowEnd !== null && piece.end > windowEnd && !covered(received, piece.start, piece.end)) {
          retry.unshift(piece);
          break;
        }
        if (!parallel && piece.start !== receipt.offset) {
          // A sequential receipt only accepts its next byte; trust the server's position.
          retry.unshift(piece);
          const fresh = await refresh();
          if (fresh) return { kind: 'job', receipt: fresh };
          if (retry[0]?.start !== receipt.offset) throw new Error(INTERRUPTED);
          continue;
        }
        if (parallel && !tryAcquire()) {
          retry.unshift(piece);
          if (!inflight.size) await waitForSlot(signal);
          break;
        }
        if (!piece.data) piece.data = await readBlob(file.slice(piece.start, piece.end));
        const current = piece;
        const holder = { loaded: 0, promise: undefined as unknown as Promise<[Piece, ChunkOutcome]> };
        holder.promise = sendChunk(receipt.upload_id, current.start, current.data as ArrayBuffer, signal, loaded => {
          holder.loaded = loaded;
          report();
        }).then(outcome => [current, outcome] as [Piece, ChunkOutcome]);
        inflight.set(current, holder);
      }
      if (!inflight.size && split && (windowWait !== null || (windowEnd !== null && (retry[0]?.start ?? cursor.position) >= windowEnd && cursor.position < size))) {
        // The server is still storing earlier parts: wait, then read the moved window.
        const receivedNow = total(received);
        if (receivedNow !== stallMark.received) stallMark = { received: receivedNow, since: Date.now() };
        else if (Date.now() - stallMark.since > SPLIT_STALL_MS) throw new Error(INTERRUPTED);
        await sleep(Math.max(10, (windowWait ?? 1) * 1000 * backoffScale), signal);
        windowWait = null;
        const current = await readReceipt(receipt.upload_id, signal);
        validateReceipt(current, size);
        if (current.status !== 'receiving') throw new Error('Storage confirmation is still in progress. Retry checks the existing upload.');
        receipt = current;
        received = receivedRanges(current);
        windowEnd = windowEndOf(current);
        continue;
      }
      if (!inflight.size) {
        if (retry.length) {
          await sleep(Math.max(10, controller.delay() * 1000), signal);
          continue;
        }
        if (cursor.position < size) {
          if (controller.delay() > 0) await sleep(controller.delay() * 1000, signal);
          continue;
        }
        if (complete()) break;
        const fresh = await refresh();
        if (fresh) return { kind: 'job', receipt: fresh };
        if (!retry.length && !complete()) throw new Error(INTERRUPTED);
        continue;
      }
      const [piece, outcome] = await Promise.race(Array.from(inflight.values(), item => item.promise));
      inflight.delete(piece);
      if (parallel) releaseSlot();
      checkActive();
      const { status, payload } = outcome;
      const code = payload?.code;
      if (status === 200 && payload) {
        validateReceipt(payload, size);
        receipt = payload;
        received = receivedRanges(payload);
        windowEnd = windowEndOf(payload);
        controller.onSuccess(piece.end - piece.start, outcome.seconds);
        failures = 0;
        lastProgress = Date.now();
        refreshes = 0;
        piece.data = null;
        report();
        continue;
      }
      if (status === 'aborted') throw abortError();
      if (split && status === 429 && code === 'part_window_full') {
        // Not congestion and not a failure: wait for the window to move.
        retry.unshift(piece);
        retry.sort((a, b) => a.start - b.start);
        windowWait = outcome.retryAfter ?? 1;
        if (payload && Number.isInteger(payload.window_end)) windowEnd = windowEndOf(payload);
        continue;
      }
      const retryable =
        status === 'network' ||
        status === 'timeout' ||
        status === 408 ||
        status === 429 ||
        (typeof status === 'number' && status >= 500 && status !== 507) ||
        code === 'range_in_flight';
      if (retryable) {
        // Other uploads of this account are using its share: wait for a turn.
        if (code === 'too_many_user_chunks') {
          if (Date.now() - lastProgress > USER_BUSY_MS) throw new Error(INTERRUPTED);
        } else if (++failures > MAX_CONSECUTIVE_FAILURES) throw new Error(INTERRUPTED);
        controller.onFailure({ retryAfter: outcome.retryAfter, timeout: status === 'timeout' });
        if (backoffScale !== 1) controller.backoffUntil = performance.now() / 1000 + controller.delay() * backoffScale;
        retry.unshift(piece);
        if (!parallel) {
          const fresh = await refresh();
          if (fresh) return { kind: 'job', receipt: fresh };
        }
        continue;
      }
      if (status === 409 || status === 410) {
        retry.unshift(piece);
        const fresh = await refresh();
        if (fresh) return { kind: 'job', receipt: fresh };
        continue;
      }
      throw requestError(payload?.error || `Chunk upload failed (${status})`, typeof status === 'number' ? status : undefined, payload);
    }
  } finally {
    if (parallel) for (let i = 0; i < inflight.size; i++) releaseSlot();
  }
  return { kind: 'sent', digest: hasher.digest('hex'), receipt };
}

async function sha256Of(file: File, checkActive: () => void): Promise<string> {
  const hasher = await createSHA256();
  hasher.init();
  for (let offset = 0; offset < file.size; offset += 16 * 1024 * 1024) {
    checkActive();
    hasher.update(new Uint8Array(await readBlob(file.slice(offset, offset + 16 * 1024 * 1024))));
  }
  return hasher.digest('hex');
}

/**
 * Small files only: ask whether this account already stores identical bytes.
 * Hashing first is cheap below DEDUP_PRECHECK_MAX_BYTES (a fraction of a
 * second); larger files go straight to the parallel upload so the first byte
 * leaves the browser immediately.
 */
async function existingCopy(file: File, signal: AbortSignal, checkActive: () => void): Promise<string | null> {
  if (!uploadDedupCheckEnabled() || file.size > DEDUP_PRECHECK_MAX_BYTES) return null;
  try {
    const digest = await sha256Of(file, checkActive);
    const answer = await apiRequest<{ exists?: boolean; file_id?: string }>('/files/upload/dedup-check/', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ sha256: digest, size_bytes: file.size }),
      signal,
    });
    return answer?.exists && typeof answer.file_id === 'string' ? answer.file_id : null;
  } catch (error) {
    if ((error as DOMException)?.name === 'AbortError') throw error;
    return null; // The check is an optimisation; uploading is always safe.
  }
}

/** Receipts remain account-scoped until a durable job is confirmed. */
export async function uploadResumableFileWithProgress<T = unknown>(file: File, options: UploadOptions = {}): Promise<ResumableUploadResult<T>> {
  const account = currentUploadAccount();
  if (!account) throw new Error('Sign in to upload files.');
  const limit = uploadLimitBytes();
  if (file.size <= 0 || file.size > limit) throw new Error(`Choose a file between 1 byte and ${limit.toLocaleString()} bytes.`);
  const internal = new AbortController();
  const outer = options.signal;
  const forward = () => internal.abort();
  if (outer?.aborted) internal.abort();
  outer?.addEventListener('abort', forward, { once: true });
  const signal = internal.signal;
  const checkActive = () => {
    if (signal.aborted || currentUploadAccount() !== account) throw abortError();
  };
  try {
    return await run<T>(file, account, { ...options, signal }, signal, checkActive);
  } finally {
    outer?.removeEventListener('abort', forward);
    internal.abort(); // Stop any request still running after an error.
  }
}

async function run<T>(file: File, account: string, options: UploadOptions, signal: AbortSignal, checkActive: () => void): Promise<ResumableUploadResult<T>> {
  const key = resumeKey(account, file, await resumeProbe(file));
  checkActive();
  const saved = loadRecord(key);
  let receipt: ResumableUploadReceipt | undefined;
  if (saved) {
    try {
      receipt = await readReceipt(saved.id, signal);
    } catch (error) {
      // Network, session and permission failures never create a second receipt.
      const status = (error as ApiRequestError).status;
      if (status !== 404 && status !== 410) throw error;
      if (completionWasRequested(key))
        throw new Error('The previous upload may have completed. Check your files before starting a new upload.');
      clearRecord(key);
    }
  }
  checkActive();
  if (!receipt) {
    const existing = await existingCopy(file, signal, checkActive);
    if (existing) {
      options.onProgress?.(100);
      return { status: 'success', file_id: existing, existing_file_id: existing } as unknown as ResumableUploadResult<T>;
    }
    receipt = await apiRequest<ResumableUploadReceipt>('/files/upload/resumable/', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      signal,
      body: JSON.stringify({
        filename: file.name,
        size_bytes: file.size,
        mime_type: file.type,
        parallel: true,
        // Files larger than one Telegram message are stored in parts (Stage 2).
        ...(splitUploadsAvailable() && file.size > SINGLE_MESSAGE_MAX_BYTES ? { split: true } : {}),
      }),
    });
    validateReceipt(receipt, file.size);
    storageSet(key, JSON.stringify({ id: receipt.upload_id, name: file.name, size: file.size, savedAt: Date.now() } satisfies ResumeRecord));
  }
  checkActive();
  validateReceipt(receipt, file.size);
  const existingJob = (value: ResumableUploadReceipt): ResumableUploadResult<T> | undefined => {
    if (!value.task_id) return undefined;
    clearRecord(key);
    return { status: 'pending', task_id: value.task_id, upload_id: value.job_id || undefined } as unknown as ResumableUploadResult<T>;
  };
  const recovered = existingJob(receipt);
  if (recovered) return recovered;
  if (receipt.chunk_mode === 'split' && (receipt.status === 'finalizing' || receipt.status === 'completed')) {
    // Every byte already arrived; only the server's part storage remains.
    const ready = await waitForSplitFile(receipt, file.size, signal, checkActive);
    clearRecord(key);
    return { status: 'success', file_id: ready.file_id } as unknown as ResumableUploadResult<T>;
  }
  if (receipt.status === 'completed' || (receipt.status === 'finalizing' && receipt.offset !== file.size))
    throw new Error('Storage confirmation is still in progress. Retry checks the existing upload.');

  const outcome = await transfer(receipt, { file, signal, checkActive, options });
  if (outcome.kind === 'job') {
    const job = existingJob(outcome.receipt);
    if (job) return job;
    throw new Error('Unable to confirm this upload.');
  }
  receipt = outcome.receipt;
  checkActive();
  markFinalizing(key);
  try {
    const result = await apiRequest<ResumableUploadResult<T> & Partial<ResumableUploadReceipt>>(
      `/files/upload/resumable/${encodeURIComponent(receipt.upload_id)}/complete/`,
      { method: 'POST', signal, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ sha256: outcome.digest }) }
    );
    checkActive();
    if (result && result.chunk_mode === 'split') {
      const ready = await waitForSplitFile(result as ResumableUploadReceipt, file.size, signal, checkActive);
      clearRecord(key);
      options.onProgress?.(100);
      return { status: 'success', file_id: ready.file_id } as unknown as ResumableUploadResult<T>;
    }
    // A repeat completion returns a receipt rather than the initial job payload.
    if (result && result.job_id && result.task_id) {
      clearRecord(key);
      return { ...result, status: 'pending', upload_id: result.job_id } as ResumableUploadResult<T>;
    }
    if (!result || typeof result !== 'object' || !('status' in result) || (!result.task_id && String(result.status) !== 'success'))
      throw new Error('Unable to confirm this upload.');
    clearRecord(key);
    return result;
  } catch (error) {
    checkActive();
    const status = (error as ApiRequestError).status;
    if (status && status >= 400 && status < 500) {
      if ((error as ApiRequestError).payload?.code === 'checksum_mismatch') storageRemove(`${key}:finalizing`);
      throw error;
    }
    // The completion response may have been lost after dispatch. GET finds
    // the exact existing job; no new receipt, bytes or automatic POST follows.
    const confirmed = await readReceipt(receipt.upload_id, signal);
    validateReceipt(confirmed, file.size);
    const job = existingJob(confirmed);
    if (job) return job;
    if (status === 507) throw error;
    throw new Error('Unable to confirm completion. Resume checks the existing upload before continuing.');
  }
}

/**
 * After the last byte of a split upload the server keeps storing parts; the
 * receipt reports progress until the file is ready (there is no task to poll).
 */
async function waitForSplitFile(
  initial: ResumableUploadReceipt,
  size: number,
  signal: AbortSignal,
  checkActive: () => void
): Promise<ResumableUploadReceipt & { file_id: string }> {
  let receipt = initial;
  let mark = { stored: -1, since: Date.now() };
  for (;;) {
    checkActive();
    if (receipt.status === 'completed' && typeof receipt.file_id === 'string') return receipt as ResumableUploadReceipt & { file_id: string };
    if (receipt.status === 'failed')
      throw new Error('The server could not verify the uploaded file. Upload it again.');
    if (receipt.status === 'expired') throw new Error('This upload expired. Upload the file again.');
    if (receipt.parts_failed) throw new Error('Part of the file could not be stored after several attempts. Try again later.');
    const stored = receipt.parts_stored ?? 0;
    if (stored !== mark.stored) mark = { stored, since: Date.now() };
    else if (Date.now() - mark.since > SPLIT_STALL_MS) throw new Error('Storage confirmation is still in progress. Retry checks the existing upload.');
    await sleep(Math.max(10, 2000 * backoffScale), signal);
    receipt = await readReceipt(initial.upload_id, signal);
    validateReceipt(receipt, size);
  }
}

export type UnfinishedUpload = {
  upload_id: string;
  filename: string;
  size_bytes: number;
  received_bytes: number;
  expires_at: string;
};

/** Unfinished browser uploads this account can still resume. */
export async function listUnfinishedUploads(signal?: AbortSignal): Promise<UnfinishedUpload[]> {
  const response = await apiRequest<{ receipts?: UnfinishedUpload[] }>('/files/upload/resumable/', { signal });
  return Array.isArray(response?.receipts) ? response.receipts : [];
}

/** Discard an unfinished upload's received bytes. */
export async function discardUnfinishedUpload(receiptId: string): Promise<void> {
  await apiRequest(`/files/upload/resumable/${encodeURIComponent(receiptId)}/`, { method: 'DELETE' });
  forgetResumeRecord(receiptId);
}
