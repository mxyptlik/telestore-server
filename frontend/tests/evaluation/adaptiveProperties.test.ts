/** INV-ADP-001 / INV-ADP-003: fast-check properties of the browser adaptive controller. */
import fc from 'fast-check';
import { describe, expect, it } from 'vitest';
import { AdaptiveController, BACKOFF_MAX_SECONDS, HARD_MAX_CONCURRENCY, MIB, parseRetryAfter } from '@/lib/adaptiveUpload';

// Nightly CI sets VITE_FAST_CHECK_RUNS for a deeper run.
const RUNS = Number(import.meta.env.VITE_FAST_CHECK_RUNS || 200);
// The deep run (2,000 cases) needs more than vitest's 5 s default on a slow machine.
const TIMEOUT = Math.max(5_000, RUNS * 30);

const event = fc.oneof(
  { weight: 3, arbitrary: fc.tuple(fc.constant('ok'), fc.integer({ min: 1, max: 64 * MIB }), fc.double({ min: 0, max: 120, noNaN: true })) },
  { weight: 1, arbitrary: fc.tuple(fc.constantFrom('fail', 'timeout'), fc.constant(0), fc.constant(0)) },
  { weight: 1, arbitrary: fc.tuple(fc.constant('retry'), fc.constant(0), fc.double({ min: 0, max: 400, noNaN: true })) },
);
const options = fc.record({
  serverMaxParallel: fc.option(fc.integer({ min: -2, max: 12 }), { nil: null }),
  maxParallel: fc.option(fc.integer({ min: -2, max: 12 }), { nil: null }),
  chunkMaxBytes: fc.integer({ min: 1, max: 128 * MIB }),
  initialChunkBytes: fc.option(fc.integer({ min: 1, max: 256 * MIB }), { nil: undefined }),
});

type Options = { serverMaxParallel: number | null; maxParallel: number | null; chunkMaxBytes: number; initialChunkBytes: number | undefined };

function run(opts: Options, script: [string, number, number][], rng: () => number) {
  let now = 0;
  const controller = new AdaptiveController({ ...opts, clock: () => now, rng });
  const states = script.map(([kind, bytes, seconds], index) => {
    now = index;
    let delay: number | null = null;
    if (kind === 'ok') controller.onSuccess(bytes, seconds);
    else if (kind === 'retry') delay = controller.onFailure({ retryAfter: seconds });
    else delay = controller.onFailure({ timeout: kind === 'timeout' });
    return { concurrency: controller.concurrency, chunk: controller.chunkSize, delay };
  });
  return { controller, states };
}

describe('[INV-ADP-001] adaptive controller bounds (fast-check)', () => {
  it('[INV-ADP-001] concurrency and chunk size always stay within their limits', () => {
    fc.assert(fc.property(options, fc.array(event, { maxLength: 80 }), fc.double({ min: 0, max: 1, maxExcluded: true, noNaN: true }),
      (opts, script, r) => {
        const { controller, states } = run(opts, script, () => r);
        let limit = HARD_MAX_CONCURRENCY;
        for (const bound of [opts.serverMaxParallel, opts.maxParallel]) if (bound !== null) limit = Math.min(limit, bound);
        expect(controller.maxConcurrency).toBe(Math.max(1, limit));
        let before = Math.min(2, controller.maxConcurrency);
        states.forEach((state, index) => {
          expect(state.concurrency).toBeGreaterThanOrEqual(1);
          expect(state.concurrency).toBeLessThanOrEqual(controller.maxConcurrency);
          expect(state.chunk).toBeGreaterThanOrEqual(controller.chunkMin);
          expect(state.chunk).toBeLessThanOrEqual(opts.chunkMaxBytes);
          if (script[index][0] === 'ok') expect(Math.abs(state.concurrency - before)).toBeLessThanOrEqual(1);
          else expect(state.concurrency).toBe(Math.max(1, Math.floor(before / 2)));
          before = state.concurrency;
        });
      }), { numRuns: RUNS, seed: 20261219 });
  }, TIMEOUT);
});

describe('[INV-ADP-003] backoff and Retry-After (fast-check)', () => {
  it('[INV-ADP-003] failures back off within the jitter window and never sooner than Retry-After', () => {
    fc.assert(fc.property(options, fc.array(event, { maxLength: 80 }), fc.double({ min: 0, max: 1, maxExcluded: true, noNaN: true }),
      (opts, script, r) => {
        const { controller, states } = run(opts, script, () => r);
        let errors = 0;
        states.forEach((state, index) => {
          const [kind, , seconds] = script[index];
          if (kind === 'ok') { errors = 0; return; }
          errors += 1;
          expect(state.delay).not.toBeNull();
          const delay = state.delay as number;
          if (kind === 'retry') {
            expect(delay).toBeGreaterThanOrEqual(seconds);
            expect(delay).toBeLessThanOrEqual(seconds * 1.1 + 1e-9);
          } else {
            const ceiling = Math.min(BACKOFF_MAX_SECONDS, 0.5 * 2 ** (errors - 1));
            expect(delay).toBeGreaterThanOrEqual(ceiling * 0.5 - 1e-9);
            expect(delay).toBeLessThanOrEqual(ceiling + 1e-9);
          }
        });
        expect(controller.delay()).toBeGreaterThanOrEqual(0);
      }), { numRuns: RUNS, seed: 20261219 });
  }, TIMEOUT);

  it('[INV-ADP-003] parseRetryAfter returns null or 0..300 seconds', () => {
    fc.assert(fc.property(fc.oneof(fc.string({ maxLength: 12 }), fc.constant(null), fc.constant(undefined)), value => {
      const seconds = parseRetryAfter(value);
      expect(seconds === null || (seconds >= 0 && seconds <= 300)).toBe(true);
    }), { numRuns: RUNS * 5, seed: 20261219 });
  }, TIMEOUT);
});
