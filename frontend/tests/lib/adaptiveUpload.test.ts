import { describe, expect, it } from 'vitest';
import { AdaptiveController, MIB, parseRetryAfter } from '@/lib/adaptiveUpload';

function seeded(seed: number) {
  let state = seed >>> 0;
  return () => {
    state = (state + 0x6d2b79f5) >>> 0;
    let t = state;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

type Network = {
  capacity: (t: number) => number;
  perStream: number;
  rtt?: number;
  errorRate?: (t: number) => number;
  retryAfter?: number;
};

/** Same discrete-time model as sdk/python/tests/test_adaptive.py. */
function simulate(network: Network, total: number, options: { serverMax?: number; chunkMax?: number; limit?: number } = {}) {
  let now = 0;
  const rng = seeded(1);
  const controller = new AdaptiveController({ serverMaxParallel: options.serverMax ?? null, chunkMaxBytes: options.chunkMax ?? 16 * MIB, clock: () => now, rng });
  const rtt = network.rtt ?? 0.05;
  const pending: number[] = [];
  let inflight: { size: number; left: number; start: number }[] = [];
  let done = 0;
  let dispatched = 0;
  let errors = 0;
  const levels: number[] = [];
  const dt = 0.01;
  while (done < total && now < (options.limit ?? 3600)) {
    if (controller.delay() === 0) {
      while (inflight.length < controller.concurrency && (pending.length || dispatched < total)) {
        let size: number;
        if (pending.length) size = pending.pop()!;
        else {
          size = controller.nextChunkSize(total - dispatched);
          dispatched += size;
        }
        inflight.push({ size, left: size, start: now });
      }
    }
    const active = inflight.filter(chunk => now >= chunk.start + rtt);
    if (active.length) {
      const rate = Math.min(network.perStream, network.capacity(now) / active.length);
      for (const chunk of active) chunk.left -= rate * dt;
    }
    now += dt;
    const finished = inflight.filter(chunk => chunk.left <= 0);
    inflight = inflight.filter(chunk => chunk.left > 0);
    for (const chunk of finished) {
      if (rng() < (network.errorRate?.(now) ?? 0)) {
        errors++;
        pending.push(chunk.size);
        controller.onFailure({ retryAfter: network.retryAfter ?? null });
      } else {
        done += chunk.size;
        controller.onSuccess(chunk.size, now - chunk.start);
      }
    }
    controller.recordProgress(done);
    levels.push(controller.concurrency);
    expect(controller.concurrency).toBeGreaterThanOrEqual(1);
    expect(controller.concurrency).toBeLessThanOrEqual(controller.maxConcurrency);
    expect(controller.chunkSize).toBeGreaterThanOrEqual(controller.chunkMin);
    expect(controller.chunkSize).toBeLessThanOrEqual(controller.chunkMax);
  }
  expect(done).toBeGreaterThanOrEqual(total);
  return { controller, levels, elapsed: now, errors };
}

function tailMean(levels: number[], fraction = 0.5) {
  const tail = levels.slice(Math.floor(levels.length * (1 - fraction)));
  return tail.reduce((sum, value) => sum + value, 0) / tail.length;
}

describe('Adaptive upload controller', () => {
  it('converges near the knee on a steady fast link', () => {
    const { controller, levels, elapsed } = simulate({ capacity: () => 40 * MIB, perStream: 10 * MIB }, 1024 * MIB);
    expect(tailMean(levels)).toBeGreaterThanOrEqual(3.3);
    expect(tailMean(levels)).toBeLessThanOrEqual(5.2);
    expect(controller.throughput!).toBeGreaterThanOrEqual(0.8 * 40 * MIB);
    expect(elapsed).toBeLessThan((1024 / 40) * 1.35);
    expect(controller.chunkSize).toBe(16 * MIB);
  });

  it('stays low with small chunks on a steady slow link', () => {
    const { controller, levels } = simulate({ capacity: () => MIB, perStream: MIB }, 40 * MIB);
    expect(tailMean(levels)).toBeLessThanOrEqual(2.6);
    expect(controller.chunkSize).toBeGreaterThanOrEqual(MIB);
    expect(controller.chunkSize).toBeLessThanOrEqual(4 * MIB);
  });

  it('opens up to the maximum on a high-latency link', () => {
    const { levels } = simulate({ capacity: () => 100 * MIB, perStream: 2 * MIB, rtt: 1 }, 400 * MIB);
    expect(Math.max(...levels)).toBe(6);
    expect(tailMean(levels)).toBeGreaterThanOrEqual(5);
  });

  it('respects the server limit and the escape hatch', () => {
    const { levels } = simulate({ capacity: () => 100 * MIB, perStream: 2 * MIB, rtt: 1 }, 100 * MIB, { serverMax: 3 });
    expect(Math.max(...levels)).toBe(3);
    const single = new AdaptiveController({ maxParallel: 1 });
    expect([single.concurrency, single.maxConcurrency]).toEqual([1, 1]);
    const tiny = new AdaptiveController({ chunkMaxBytes: 4 });
    expect([tiny.chunkMin, tiny.chunkMax, tiny.chunkSize]).toEqual([4, 4, 4]);
  });

  it('stays bounded on a bursty link', () => {
    const { controller, levels, errors } = simulate({ capacity: t => (Math.floor(t / 5) % 2 === 0 ? 20 * MIB : 2 * MIB), perStream: 5 * MIB }, 200 * MIB);
    expect(errors).toBe(0);
    expect(levels.every(level => level >= 1 && level <= 6)).toBe(true);
    expect(controller.speed).toBeGreaterThan(0);
  });

  it('drives concurrency down as errors rise', () => {
    const { levels, errors } = simulate({ capacity: () => 40 * MIB, perStream: 10 * MIB, errorRate: t => Math.min(0.6, t / 20) }, 400 * MIB, { limit: 20000 });
    expect(errors).toBeGreaterThan(10);
    expect(tailMean(levels, 0.3)).toBeLessThanOrEqual(2);
  });

  it('halves and waits at least Retry-After on 429', () => {
    let now = 0;
    const controller = new AdaptiveController({ clock: () => now, rng: () => 0.5 });
    controller.concurrency = 6;
    const delay = controller.onFailure({ retryAfter: 7 });
    expect(controller.concurrency).toBe(3);
    expect(delay).toBeGreaterThanOrEqual(7);
    expect(delay).toBeLessThanOrEqual(7.7);
    now = 7;
    expect(controller.delay()).toBeGreaterThan(0);
    now = 8;
    expect(controller.delay()).toBe(0);
    controller.onFailure();
    controller.onFailure();
    expect(controller.concurrency).toBe(1);
  });

  it('grows and caps backoff without Retry-After, and shrinks chunks on timeouts', () => {
    const controller = new AdaptiveController({ clock: () => 0, rng: () => 1 });
    const delays = Array.from({ length: 10 }, () => controller.onFailure());
    expect(delays.slice(0, 4)).toEqual([0.5, 1, 2, 4]);
    expect(Math.max(...delays)).toBe(30);
    const timeouts = new AdaptiveController({ rng: () => 0 });
    for (let i = 0; i < 10; i++) timeouts.onFailure({ timeout: true });
    expect(timeouts.chunkSize).toBe(MIB);
  });

  it('smooths speed and computes ETA', () => {
    let now = 0;
    const controller = new AdaptiveController({ clock: () => now });
    expect(controller.eta(100)).toBeNull();
    for (let second = 1; second <= 5; second++) {
      now = second;
      controller.recordProgress(second * 2 * MIB);
    }
    expect(controller.speed).toBeCloseTo(2 * MIB);
    expect(controller.eta(10 * MIB)).toBeCloseTo(5);
  });

  it('parses Retry-After', () => {
    expect(parseRetryAfter('3')).toBe(3);
    expect(parseRetryAfter(' 1.5 ')).toBe(1.5);
    expect(parseRetryAfter('Wed, 21 Oct 2015 07:28:00 GMT')).toBeNull();
    expect(parseRetryAfter('-1')).toBeNull();
    expect(parseRetryAfter('')).toBeNull();
    expect(parseRetryAfter('99999')).toBe(300);
    expect(parseRetryAfter(null)).toBeNull();
  });

  it('matches the Python SDK golden trace exactly', () => {
    // Same script and expected states as sdk/python/tests/test_adaptive.py.
    const events: [string, number, number][] = [
      ...Array(5).fill(['ok', 8, 4]),
      ...Array(6).fill(['ok', 8, 6]),
      ...Array(11).fill(['ok', 8, 4]),
      ...Array(4).fill(['ok', 8, 1]),
      ['fail', 0, 0],
      ['timeout', 0, 0],
      ...Array(3).fill(['ok', 2, 9]),
    ];
    let now = 0;
    const controller = new AdaptiveController({ clock: () => now, rng: () => 0.5, chunkMaxBytes: 16 * MIB });
    const states = events.map(([kind, mib, seconds], index) => {
      now = index;
      if (kind === 'ok') controller.onSuccess(mib * MIB, seconds);
      else controller.onFailure({ timeout: kind === 'timeout' });
      return [controller.concurrency, Math.floor(controller.chunkSize / 1024)];
    });
    expect(states).toEqual([
      [2, 8192], [2, 8192], [2, 8192], [2, 8192], [3, 8192], [3, 8192], [3, 8192], [3, 4736], [3, 4736],
      [3, 4736], [2, 4736], [2, 4736], [2, 4736], [2, 4736], [2, 4736], [2, 4736], [2, 4736], [2, 4736],
      [2, 4736], [2, 4736], [2, 4736], [2, 4736], [2, 9472], [2, 15488], [2, 15488], [3, 15488], [1, 15488],
      [1, 7744], [1, 14272], [1, 14272], [1, 7296],
    ]);
  });
});
