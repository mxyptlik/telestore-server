/**
 * Adaptive upload concurrency and chunk sizing (no machine learning).
 *
 * Mirrors sdk/python/telestore/adaptive.py exactly (same constants, same
 * decisions); both sides share a golden-trace test. In the style of TCP
 * congestion control:
 *  - start with 2 chunks in flight; after each measurement window probe one
 *    more and keep it only if aggregate throughput rose by at least 10%,
 *    otherwise step back and hold for a while;
 *  - if throughput is flat while per-chunk latency rises sharply, step down;
 *  - on an error, timeout, 429 or 5xx halve (minimum 1) and back off with
 *    jitter, honouring Retry-After;
 *  - size chunks to take about 2-5 s at the measured per-stream speed, within
 *    [1 MiB, server maximum].
 * The same measurements give a smoothed speed and ETA for the progress UI.
 */
export const MIB = 1024 * 1024;
export const HARD_MAX_CONCURRENCY = 6;
const INITIAL_CONCURRENCY = 2;
const MIN_CHUNK_BYTES = MIB;
const DEFAULT_INITIAL_CHUNK_BYTES = 8 * MIB;
const CHUNK_ALIGN_BYTES = 64 * 1024;
const TARGET_CHUNK_SECONDS = 3;
const CHUNK_SECONDS_LOW = 2;
const CHUNK_SECONDS_HIGH = 5;
const EWMA_ALPHA = 0.3;
const GAIN_THRESHOLD = 0.1;
const LATENCY_RISE = 1.5;
const HOLD_WINDOWS = 2;
const BACKOFF_BASE_SECONDS = 0.5;
export const BACKOFF_MAX_SECONDS = 30;
const SPEED_SAMPLE_SECONDS = 0.5;

export type AdaptiveOptions = {
  serverMaxParallel?: number | null;
  maxParallel?: number | null;
  chunkMaxBytes?: number;
  initialChunkBytes?: number;
  /** Seconds, monotonic. */
  clock?: () => number;
  rng?: () => number;
};

function ewma(current: number | null, sample: number): number {
  return current === null ? sample : current + EWMA_ALPHA * (sample - current);
}

export class AdaptiveController {
  readonly maxConcurrency: number;
  readonly chunkMax: number;
  readonly chunkMin: number;
  concurrency: number;
  chunkSize: number;
  streamSpeed: number | null = null;
  latency: number | null = null;
  throughput: number | null = null;
  speed: number | null = null;
  consecutiveErrors = 0;
  backoffUntil = 0;
  readonly decisions: [string, number, number][] = [];
  private readonly clock: () => number;
  private readonly rng: () => number;
  private probe: [number, number] | null = null;
  private hold = 0;
  private lastTput: number | null = null;
  private baselineLatency: number | null = null;
  private settle = 0;
  private windowRates: number[] = [];
  private windowLatencies: number[] = [];
  private speedMark: [number, number] | null = null;

  constructor(options: AdaptiveOptions = {}) {
    let limit = HARD_MAX_CONCURRENCY;
    for (const bound of [options.serverMaxParallel, options.maxParallel]) {
      if (bound !== undefined && bound !== null) limit = Math.min(limit, Math.trunc(bound));
    }
    this.maxConcurrency = Math.max(1, limit);
    this.concurrency = Math.min(INITIAL_CONCURRENCY, this.maxConcurrency);
    this.chunkMax = Math.max(1, Math.trunc(options.chunkMaxBytes ?? 16 * MIB));
    this.chunkMin = Math.min(MIN_CHUNK_BYTES, this.chunkMax);
    this.clock = options.clock ?? (() => performance.now() / 1000);
    this.rng = options.rng ?? Math.random;
    this.chunkSize = this.clampChunk(options.initialChunkBytes ?? DEFAULT_INITIAL_CHUNK_BYTES);
    this.resetWindow();
  }

  private clampChunk(raw: number): number {
    let value = Math.trunc(Math.max(this.chunkMin, Math.min(this.chunkMax, raw)));
    if (value >= CHUNK_ALIGN_BYTES * 2 && value < this.chunkMax) value -= value % CHUNK_ALIGN_BYTES;
    return Math.max(this.chunkMin, Math.min(this.chunkMax, value));
  }

  private resetWindow(): void {
    this.settle = this.concurrency;
    this.windowRates = [];
    this.windowLatencies = [];
  }

  private setLevel(level: number, reason: string): void {
    const next = Math.max(1, Math.min(this.maxConcurrency, level));
    if (next !== this.concurrency) {
      this.concurrency = next;
      this.decisions.push([reason, next, this.chunkSize]);
    }
    this.resetWindow();
  }

  nextChunkSize(remaining?: number): number {
    return remaining === undefined ? this.chunkSize : Math.max(1, Math.min(this.chunkSize, Math.trunc(remaining)));
  }

  /** Seconds to wait before dispatching another request. */
  delay(): number {
    return Math.max(0, this.backoffUntil - this.clock());
  }

  onSuccess(bytes: number, seconds: number): void {
    const elapsed = Math.max(seconds, 1e-3);
    this.consecutiveErrors = 0;
    this.latency = ewma(this.latency, elapsed);
    this.streamSpeed = ewma(this.streamSpeed, bytes / elapsed);
    this.resizeChunks();
    if (this.settle > 0) {
      // Completions of chunks started at the previous level are not evidence.
      this.settle -= 1;
      return;
    }
    this.windowRates.push(bytes / elapsed);
    this.windowLatencies.push(elapsed);
    if (this.windowLatencies.length >= Math.max(3, this.concurrency)) {
      const count = this.windowRates.length;
      const meanRate = this.windowRates.reduce((sum, value) => sum + value, 0) / count;
      const meanLatency = this.windowLatencies.reduce((sum, value) => sum + value, 0) / count;
      this.decide(this.concurrency * meanRate, meanLatency);
    }
  }

  private decide(tput: number, lat: number): void {
    this.throughput = ewma(this.throughput, tput);
    const lastTput = this.lastTput;
    this.lastTput = tput;
    if (this.probe !== null) {
      const [baseTput] = this.probe;
      this.probe = null;
      if (tput < baseTput * (1 + GAIN_THRESHOLD)) {
        this.hold = HOLD_WINDOWS;
        this.lastTput = baseTput;
        this.setLevel(this.concurrency - 1, 'probe-rejected');
        return;
      }
      this.baselineLatency = lat;
    }
    if (
      this.baselineLatency !== null &&
      lat > this.baselineLatency * LATENCY_RISE &&
      lastTput !== null &&
      tput < lastTput * (1 + GAIN_THRESHOLD)
    ) {
      this.hold = HOLD_WINDOWS;
      this.baselineLatency = lat;
      this.setLevel(this.concurrency - 1, 'latency-rise');
      return;
    }
    if (this.baselineLatency === null || lat < this.baselineLatency) this.baselineLatency = lat;
    if (this.hold > 0) {
      this.hold -= 1;
      this.resetWindow();
      return;
    }
    if (this.concurrency < this.maxConcurrency) {
      this.probe = [tput, lat];
      this.setLevel(this.concurrency + 1, 'probe');
      return;
    }
    this.resetWindow();
  }

  private resizeChunks(): void {
    if (!this.streamSpeed) return;
    const expected = this.chunkSize / this.streamSpeed;
    if (expected >= CHUNK_SECONDS_LOW && expected <= CHUNK_SECONDS_HIGH) return;
    let desired = this.streamSpeed * TARGET_CHUNK_SECONDS;
    desired = Math.max(this.chunkSize / 2, Math.min(this.chunkSize * 2, desired));
    this.chunkSize = this.clampChunk(desired);
  }

  /** Report a failed chunk; returns the imposed backoff in seconds. */
  onFailure(options: { retryAfter?: number | null; timeout?: boolean } = {}): number {
    const now = this.clock();
    this.consecutiveErrors += 1;
    this.probe = null;
    this.hold = HOLD_WINDOWS;
    if (options.timeout) this.chunkSize = this.clampChunk(this.chunkSize / 2);
    this.setLevel(Math.floor(this.concurrency / 2), 'backoff');
    let delay: number;
    if (options.retryAfter !== undefined && options.retryAfter !== null && options.retryAfter >= 0) {
      delay = options.retryAfter * (1 + 0.1 * this.rng());
    } else {
      const ceiling = Math.min(BACKOFF_MAX_SECONDS, BACKOFF_BASE_SECONDS * 2 ** (this.consecutiveErrors - 1));
      delay = ceiling * (0.5 + 0.5 * this.rng());
    }
    this.backoffUntil = Math.max(this.backoffUntil, now + delay);
    return delay;
  }

  /** Feed cumulative bytes sent (may include partial chunk progress). */
  recordProgress(totalSent: number): void {
    const now = this.clock();
    if (this.speedMark === null) {
      this.speedMark = [now, totalSent];
      return;
    }
    const [then, sent] = this.speedMark;
    if (now - then < SPEED_SAMPLE_SECONDS) return;
    this.speed = ewma(this.speed, Math.max(0, totalSent - sent) / (now - then));
    this.speedMark = [now, totalSent];
  }

  /** Seconds left, or null until a speed has been measured. */
  eta(remainingBytes: number): number | null {
    const speed = this.speed || this.throughput;
    if (!speed || speed <= 0) return null;
    return Math.max(0, remainingBytes) / speed;
  }
}

/** Seconds from a Retry-After header (delta-seconds form only), capped at 300. */
export function parseRetryAfter(value: string | null | undefined): number | null {
  if (value === null || value === undefined || !value.trim()) return null;
  const seconds = Number(value.trim());
  if (Number.isNaN(seconds) || seconds < 0) return null;
  return Math.min(seconds, 300);
}

export type ByteRange = [number, number];

/**
 * Pick the next piece of a split upload (Stage 2, INV-PRT-006): the lowest
 * missing bytes, never crossing `windowEnd` (the first byte the server
 * refuses right now; null when the receipt has no window). Returns the piece
 * (or null when nothing may be sent until the window moves) and the missing
 * ranges left. Same function as `take_window_piece` in the Python SDK; both
 * are pinned by one golden trace.
 */
export function takeWindowPiece(
  missing: ByteRange[],
  windowEnd: number | null,
  chunkSize: number
): { piece: ByteRange | null; remaining: ByteRange[] } {
  const remaining = missing.map(([s, e]) => [s, e] as ByteRange);
  if (!remaining.length || chunkSize < 1) return { piece: null, remaining };
  const [start, rangeEnd] = remaining[0];
  let end = rangeEnd;
  if (windowEnd !== null) {
    if (start >= windowEnd) return { piece: null, remaining };
    end = Math.min(end, windowEnd);
  }
  const stop = Math.min(end, start + chunkSize);
  if (stop >= remaining[0][1]) remaining.shift();
  else remaining[0][0] = stop;
  return { piece: [start, stop], remaining };
}
