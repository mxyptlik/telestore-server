"""Compare sequential and adaptive parallel resumable uploads.

Two modes:

``simulate`` (default, offline)
    Replays both strategies over a modelled network link: total bandwidth,
    a per-connection ceiling (one TCP stream rarely fills a long, fat link),
    round-trip time and random chunk failures. The adaptive run uses the SDK's
    real :class:`telestore.adaptive.AdaptiveController`; the sequential run
    reproduces the 0.2.x flow (hash the whole file first, then 8 MiB chunks
    one at a time). Nothing touches the network.

        python tools/bench_upload.py --size-mib 1024 --bandwidth-mbps 200 \
            --stream-mbps 40 --rtt-ms 120

``live``
    Uploads a generated file of random bytes to a TeleStore server you run
    yourself, once with ``parallel=False`` and once with the adaptive engine,
    and prints the same numbers. It refuses hosted servers unless
    ``--allow-remote`` is given, so it is never pointed at production by
    accident. Each run stores a real file in that account.

        python tools/bench_upload.py live --base-url http://127.0.0.1:8000 \
            --api-key "$TELESTORE_API_KEY" --size-mib 256

Reported per run: time until the first chunk is sent (simulate) or
acknowledged (live), average MB/s over the whole run, and total time until the
server has every byte (storage on Telegram happens afterwards and is excluded).
"""
from __future__ import annotations

import argparse
import os
import random
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'sdk' / 'python'))

from telestore.adaptive import AdaptiveController  # noqa: E402

MIB = 1024 * 1024
LEGACY_CHUNK = 8 * MIB
LOCAL_HOSTS = {'localhost', '127.0.0.1', '::1', '0.0.0.0'}


@dataclass
class Link:
    bandwidth: float  # bytes/s shared by all requests
    stream_cap: float  # bytes/s one request can reach on its own
    rtt: float  # seconds of request/ack overhead per chunk
    failure_rate: float = 0.0
    hash_rate: float = 400 * MIB  # bytes/s for the legacy up-front SHA-256
    server_max_parallel: int = 3
    chunk_max: int = 16 * MIB


@dataclass
class Result:
    strategy: str
    first_byte_seconds: float
    total_seconds: float
    size: int
    requests: int = 0
    failures: int = 0
    peak_parallel: int = 0
    levels: List[int] = field(default_factory=list)

    @property
    def mb_per_second(self) -> float:
        return self.size / MIB / self.total_seconds if self.total_seconds else 0.0


@dataclass
class _Request:
    offset: int
    length: int
    started: float
    overhead: float
    remaining: float
    fails: bool


def _simulate(size: int, link: Link, *, adaptive: bool, seed: int, step: float = 0.005) -> Result:
    rng = random.Random(seed)
    now = 0.0
    clock = lambda: now  # noqa: E731 - read by the controller
    controller = AdaptiveController(server_max_parallel=link.server_max_parallel, chunk_max_bytes=link.chunk_max,
                                    clock=clock, rng=rng.random) if adaptive else None
    # Legacy flow reads the whole file once to hash it before the first chunk.
    now = 0.0 if adaptive else size / link.hash_rate
    result = Result('adaptive' if adaptive else 'sequential', first_byte_seconds=-1.0, total_seconds=0.0, size=size)
    pending: List[tuple] = [(0, size)]  # byte ranges still to send
    inflight: List[_Request] = []
    done = 0

    def take(length: int) -> Optional[tuple]:
        if not pending:
            return None
        start, end = pending.pop(0)
        if end - start > length:
            pending.insert(0, (start + length, end))
            end = start + length
        return start, end

    while done < size:
        limit = controller.concurrency if controller else 1
        while len(inflight) < limit and pending and (controller is None or controller.delay() <= 0):
            length = controller.next_chunk_size(sum(e - s for s, e in pending)) if controller else LEGACY_CHUNK
            start, end = take(length)
            inflight.append(_Request(start, end - start, now, link.rtt, float(end - start), rng.random() < link.failure_rate))
            result.requests += 1
            if result.first_byte_seconds < 0:
                result.first_byte_seconds = now
        result.peak_parallel = max(result.peak_parallel, len(inflight))
        moving = [r for r in inflight if r.overhead <= 0]
        share = min(link.stream_cap, link.bandwidth / len(moving)) if moving else 0.0
        now += step
        for request in list(inflight):
            if request.overhead > 0:
                request.overhead -= step
                continue
            request.remaining -= share * step
            if request.remaining > 0:
                continue
            inflight.remove(request)
            elapsed = max(now - request.started, 1e-6)
            if request.fails:
                result.failures += 1
                pending.insert(0, (request.offset, request.offset + request.length))
                pending.sort()
                if controller:
                    controller.on_failure()
                continue
            done += request.length
            if controller:
                controller.on_success(request.length, elapsed)
                controller.record_progress(done)
                result.levels.append(controller.concurrency)
    result.total_seconds = now
    return result


def simulate(size: int, link: Link, seed: int = 7) -> List[Result]:
    return [_simulate(size, link, adaptive=False, seed=seed), _simulate(size, link, adaptive=True, seed=seed)]


def _is_local(base_url: str) -> bool:
    host = (urlparse(base_url).hostname or '').lower()
    return host in LOCAL_HOSTS or host.endswith('.localhost') or host.endswith('.test')


def live(base_url: str, api_key: str, size: int, *, allow_remote: bool = False, client_factory=None) -> List[Result]:
    if not _is_local(base_url) and not allow_remote:
        raise SystemExit(f'Refusing to benchmark {base_url}: pass --allow-remote for a server you operate.')
    if client_factory is None:
        from telestore import TeleStoreClient
        client_factory = lambda: TeleStoreClient(api_key=api_key, base_url=base_url)  # noqa: E731
    results = []
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / 'bench.bin'
        with open(path, 'wb') as handle:
            remaining = size
            while remaining:
                block = os.urandom(min(remaining, 4 * MIB))
                handle.write(block)
                remaining -= len(block)
        for strategy, parallel in (('sequential', False), ('adaptive', True)):
            client = client_factory()
            first = [-1.0]
            started = time.monotonic()

            def progress(sent, total, first=first, started=started):
                if first[0] < 0 and sent > 0:
                    first[0] = time.monotonic() - started

            client.upload_resumable_async(path, filename=f'bench-{strategy}.bin', parallel=parallel, progress=progress)
            results.append(Result(strategy, first[0], time.monotonic() - started, size))
    return results


def report(results: List[Result], out=sys.stdout) -> None:
    out.write(f"{'strategy':<12}{'first chunk s':>15}{'MB/s':>10}{'total s':>10}{'requests':>10}{'failures':>10}{'peak':>6}\n")
    for item in results:
        out.write(f'{item.strategy:<12}{item.first_byte_seconds:>15.2f}{item.mb_per_second:>10.1f}{item.total_seconds:>10.1f}'
                  f'{item.requests:>10}{item.failures:>10}{item.peak_parallel:>6}\n')
    if len(results) == 2 and results[0].total_seconds:
        out.write(f'speed-up: {results[0].total_seconds / results[1].total_seconds:.2f}x total time\n')


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    parser.add_argument('mode', nargs='?', choices=('simulate', 'live'), default='simulate')
    parser.add_argument('--size-mib', type=float, default=1024)
    parser.add_argument('--bandwidth-mbps', type=float, default=200, help='simulate: total link speed (megabits/s)')
    parser.add_argument('--stream-mbps', type=float, default=40, help='simulate: one connection\'s ceiling (megabits/s)')
    parser.add_argument('--rtt-ms', type=float, default=120, help='simulate: per-chunk request/ack overhead')
    parser.add_argument('--failure-rate', type=float, default=0.0, help='simulate: share of chunks that fail once')
    parser.add_argument('--server-max-parallel', type=int, default=3)
    parser.add_argument('--seed', type=int, default=7)
    parser.add_argument('--base-url', default='http://127.0.0.1:8000')
    parser.add_argument('--api-key', default=os.environ.get('TELESTORE_API_KEY', ''))
    parser.add_argument('--allow-remote', action='store_true')
    args = parser.parse_args(argv)
    size = int(args.size_mib * MIB)
    if args.mode == 'live':
        if not args.api_key:
            parser.error('live mode needs --api-key or TELESTORE_API_KEY')
        results = live(args.base_url, args.api_key, size, allow_remote=args.allow_remote)
    else:
        link = Link(bandwidth=args.bandwidth_mbps * 1e6 / 8, stream_cap=args.stream_mbps * 1e6 / 8,
                    rtt=args.rtt_ms / 1000, failure_rate=args.failure_rate,
                    server_max_parallel=args.server_max_parallel)
        results = simulate(size, link, seed=args.seed)
    report(results)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
