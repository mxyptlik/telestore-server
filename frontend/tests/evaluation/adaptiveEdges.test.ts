/**
 * L7 follow-up: exact checks for adaptive-controller behaviour that mutation
 * testing showed no other test pinned down (docs/evaluation/RESULTS.md, mutation
 * section). sdk/python/tests/test_eval_adaptive_edges.py checks the same cases
 * against the Python controller.
 */
import { afterEach, describe, expect, it, vi } from 'vitest';
import { AdaptiveController, MIB } from '@/lib/adaptiveUpload';

/** Level 6 with a measured baseline of 1 s per chunk, then a failure halves it to 3. */
function afterBackoffFromSix() {
  const controller = new AdaptiveController({ chunkMaxBytes: 64 * MIB, clock: () => 0, rng: () => 0 });
  controller.concurrency = 6;
  for (let i = 0; i < 2; i++) controller.onSuccess(4 * MIB, 1); // settle
  for (let i = 0; i < 6; i++) controller.onSuccess(4 * MIB, 1); // window: 24 MiB/s at 1 s per chunk
  controller.onFailure({ retryAfter: 0 });
  expect(controller.concurrency).toBe(3);
  for (let i = 0; i < 3; i++) controller.onSuccess(4 * MIB, 1); // settle at the new level
  return controller;
}

afterEach(() => vi.restoreAllMocks());

describe('[INV-ADP-001] adaptive controller edge cases', () => {
  it('starts with no decisions recorded and no backoff', () => {
    expect(new AdaptiveController().decisions).toEqual([]);
    expect(new AdaptiveController().chunkMax).toBe(16 * MIB);
    expect(new AdaptiveController({ clock: () => 0 }).delay()).toBe(0);
  });

  it('caps the next chunk at the bytes remaining, never below one byte', () => {
    const controller = new AdaptiveController({ initialChunkBytes: 8 * MIB, chunkMaxBytes: 16 * MIB });
    expect(controller.nextChunkSize()).toBe(8 * MIB);
    expect(controller.nextChunkSize(100)).toBe(100);
    expect(controller.nextChunkSize(0)).toBe(1);
    expect(controller.nextChunkSize(64 * MIB)).toBe(8 * MIB);
  });

  it('aligns chunk sizes to 64 KiB, except a server maximum that is not aligned', () => {
    const odd = 3 * MIB + 12345;
    expect(new AdaptiveController({ chunkMaxBytes: odd, initialChunkBytes: 64 * MIB }).chunkSize).toBe(odd);
    expect(new AdaptiveController({ chunkMaxBytes: odd, initialChunkBytes: 2 * MIB + 100 }).chunkSize).toBe(2 * MIB);
  });

  it('keeps the chunk size while a chunk takes 2 to 5 seconds, inclusive', () => {
    for (const seconds of [2, 3.5, 5]) {
      const controller = new AdaptiveController({ initialChunkBytes: 8 * MIB, clock: () => 0 });
      controller.onSuccess(8 * MIB, seconds);
      expect(controller.chunkSize).toBe(8 * MIB);
    }
  });

  it('ignores an empty acknowledgement when sizing chunks', () => {
    const controller = new AdaptiveController({ initialChunkBytes: 8 * MIB, clock: () => 0 });
    controller.onSuccess(0, 1);
    expect(controller.chunkSize).toBe(8 * MIB);
  });

  it('steps down when mean latency rises 1.5x across window sizes with flat throughput', () => {
    const controller = afterBackoffFromSix();
    for (let i = 0; i < 3; i++) controller.onSuccess(4 * MIB, 1.6); // 7.5 MiB/s, slower per chunk
    expect(controller.concurrency).toBe(2); // one step down, not a halving
    expect(controller.decisions[controller.decisions.length - 1]?.[0]).toBe('latency-rise');
  });

  it('does not step down for higher latency when throughput rose', () => {
    const controller = afterBackoffFromSix();
    for (let i = 0; i < 3; i++) controller.onSuccess(16 * MIB, 1.6); // 30 MiB/s: more than 10% up
    expect(controller.concurrency).toBe(3);
    expect(controller.decisions[controller.decisions.length - 1]?.[0]).toBe('backoff');
  });

  it('samples progress speed at most every half second, in bytes per second', () => {
    let now = 10;
    const controller = new AdaptiveController({ clock: () => now });
    controller.recordProgress(0);
    now = 10.4;
    controller.recordProgress(MIB); // too soon: ignored
    expect(controller.speed).toBeNull();
    now = 10.5;
    controller.recordProgress(2 * MIB); // exactly 0.5 s later: 4 MiB/s
    expect(controller.speed).toBe(4 * MIB);
    expect(controller.eta(8 * MIB)).toBe(2);
    expect(controller.eta(-5)).toBe(0);
  });

  it('measures time in seconds by default', () => {
    const clock = vi.spyOn(performance, 'now').mockReturnValue(1000);
    const controller = new AdaptiveController();
    controller.recordProgress(0);
    clock.mockReturnValue(2000); // one second later
    controller.recordProgress(3 * MIB);
    expect(controller.speed).toBe(3 * MIB);
  });
});
