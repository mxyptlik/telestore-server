// @vitest-environment jsdom
/**
 * L4 (fast-check): the browser resumable engine against the in-memory server model.
 *
 * Random file sizes, chunk limits, parallelism, injected chunk failures (network,
 * 5xx, 429 with Retry-After) and a "stale tab" that records the same file's bytes
 * on random ranges while the upload runs. Whatever happens:
 *   - bytes the server recorded are always the file's bytes        [INV-CHK-001]
 *   - the browser never has more chunks in flight than allowed      [INV-CHK-006]
 *   - the upload finishes with exactly one finalize, or stops with the
 *     resumable INTERRUPTED error and a second attempt finishes it  [INV-CHK-008]
 *   - resuming reuses the same receipt                               [INV-CHK-005]
 */
import fc from 'fast-check';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { setUploadAccount } from '@/lib/api';
import { resetUploadBudget, setUploadBackoffScale, uploadResumableFileWithProgress } from '@/lib/resumableUpload';
import { FakeUploadServer, bytes } from '../lib/fakeUploadServer';

// Nightly CI sets VITE_FAST_CHECK_RUNS for a deeper run.
const RUNS = Number(import.meta.env.VITE_FAST_CHECK_RUNS || 40);
let server: FakeUploadServer;
let fileCounter = 0;

beforeEach(() => {
  localStorage.clear();
  sessionStorage.clear();
  resetUploadBudget();
  setUploadBackoffScale(0.0001);
  setUploadAccount('owner@example.test');
});
afterEach(() => {
  setUploadAccount(null);
  setUploadBackoffScale(1);
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const failure = fc.oneof(
  fc.constant({ status: 'network' as const }),
  fc.constant({ status: 500 }),
  fc.constant({ status: 503 }),
  fc.constant({ status: 429, headers: { 'Retry-After': '0' } }),
);
const scenario = fc.record({
  size: fc.integer({ min: 1, max: 9000 }),
  chunkMax: fc.integer({ min: 256, max: 4096 }),
  maxParallel: fc.integer({ min: 1, max: 4 }),
  parallel: fc.boolean(),
  failures: fc.array(failure, { maxLength: 6 }),
  stale: fc.array(fc.tuple(fc.double({ min: 0, max: 1, maxExcluded: true, noNaN: true }), fc.integer({ min: 1, max: 3000 }), fc.nat(10)), { maxLength: 3 }),
  seed: fc.integer({ min: 1, max: 1000 }),
});

function checkRecorded(content: Uint8Array) {
  for (const record of server.receipts.values()) {
    for (const [start, end] of record.ranges) {
      expect(Array.from(record.bytes.subarray(start, end))).toEqual(Array.from(content.subarray(start, end)));
    }
  }
}

describe('[INV-CHK-001] [INV-CHK-006] [INV-CHK-008] browser resumable engine (fast-check)', () => {
  it('[INV-CHK-001] [INV-CHK-005] [INV-CHK-006] [INV-CHK-008] uploads finish correctly or resume to completion', async () => {
    await fc.assert(fc.asyncProperty(scenario, async sc => {
      server = new FakeUploadServer().install();
      server.latency = 0;
      server.parallel = sc.parallel;
      server.chunkMax = sc.chunkMax;
      server.maxParallel = sc.maxParallel;
      server.chunkFailures = [...sc.failures];
      const content = bytes(sc.size, sc.seed);
      const file = new File([content as BlobPart], `prop-${++fileCounter}.bin`, { lastModified: 1000 });
      // A stale tab uploading the same file records true bytes at random moments.
      let patches = 0;
      server.onPatch = () => {
        patches++;
        for (const [where, length, atPatch] of sc.stale) {
          if (atPatch !== patches) continue;
          const record = Array.from(server.receipts.values()).pop()!;
          if (record.mode !== 'parallel' || record.status !== 'receiving') continue;
          const start = Math.floor(where * record.size);
          const end = Math.min(record.size, start + length);
          if (server.receipt(record).received_ranges?.some(([s, e]: number[]) => s < end && start < e)) continue;
          record.bytes.set(content.subarray(start, end), start);
          record.ranges.push([start, end]);
        }
      };
      let result;
      try {
        result = await uploadResumableFileWithProgress(file);
      } catch (error) {
        expect(String(error)).toContain('Resume to continue');
        checkRecorded(content);
        server.chunkFailures = [];
        server.onPatch = undefined;
        result = await uploadResumableFileWithProgress(file); // the user presses Resume
        expect(server.created).toHaveLength(1); // same receipt, no new one
      }
      expect(result).toMatchObject({ status: 'pending' });
      checkRecorded(content);
      const finished = Array.from(server.receipts.values()).filter(record => record.jobId !== null);
      expect(finished).toHaveLength(1);
      expect(Array.from(finished[0].bytes)).toEqual(Array.from(content));
      expect(server.peak).toBeLessThanOrEqual(sc.parallel ? sc.maxParallel : 1);
      vi.unstubAllGlobals();
    }), { numRuns: RUNS, seed: 20261219, endOnFailure: true });
  }, Math.max(120_000, RUNS * 500)); // about 0.2 s a run on a slow laptop; the deep run needs more than 2 min
});
