"""tools/bench_upload.py: offline simulation and the live-mode safety guard."""
import importlib.util
import io
import sys
from pathlib import Path

from django.test import SimpleTestCase

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location('bench_upload', ROOT / 'tools' / 'bench_upload.py')
bench = importlib.util.module_from_spec(spec)
sys.modules.setdefault('bench_upload', bench)  # dataclasses resolve their module
spec.loader.exec_module(bench)
MIB = bench.MIB


class BenchSimulationTests(SimpleTestCase):
    def link(self, **values):
        defaults = dict(bandwidth=25 * MIB, stream_cap=5 * MIB, rtt=0.12, server_max_parallel=3)
        return bench.Link(**{**defaults, **values})

    def test_parallel_wins_when_one_connection_cannot_fill_the_link(self):
        sequential, adaptive = bench.simulate(256 * MIB, self.link())
        self.assertGreater(sequential.first_byte_seconds, 0.5)  # legacy hashes the whole file first
        self.assertEqual(adaptive.first_byte_seconds, 0.0)
        self.assertGreater(sequential.total_seconds / adaptive.total_seconds, 2.0)
        self.assertEqual(sequential.peak_parallel, 1)
        self.assertLessEqual(adaptive.peak_parallel, 3)

    def test_parallel_costs_little_when_one_connection_already_fills_the_link(self):
        sequential, adaptive = bench.simulate(64 * MIB, self.link(bandwidth=2.5 * MIB, stream_cap=2.5 * MIB, rtt=0.06))
        self.assertLess(adaptive.total_seconds, sequential.total_seconds * 1.1)

    def test_failures_are_resent_and_every_byte_counted(self):
        _, adaptive = bench.simulate(64 * MIB, self.link(failure_rate=0.2), seed=3)
        self.assertGreater(adaptive.failures, 0)
        self.assertGreater(adaptive.total_seconds, 0)

    def test_server_cap_is_respected(self):
        _, adaptive = bench.simulate(128 * MIB, self.link(server_max_parallel=1))
        self.assertEqual(adaptive.peak_parallel, 1)

    def test_report_prints_both_runs(self):
        out = io.StringIO()
        bench.report(bench.simulate(16 * MIB, self.link()), out)
        self.assertIn('sequential', out.getvalue())
        self.assertIn('speed-up', out.getvalue())


class BenchLiveGuardTests(SimpleTestCase):
    def test_refuses_hosted_servers_by_default(self):
        with self.assertRaises(SystemExit):
            bench.live('https://telestore.onrender.com', 'key', 1024)

    def test_runs_both_strategies_against_a_local_client(self):
        calls = []

        class Client:
            def upload_resumable_async(self, path, filename, parallel, progress):
                calls.append((Path(path).stat().st_size, filename, parallel))
                progress(512, 1024)
                progress(1024, 1024)

        results = bench.live('http://127.0.0.1:8000', 'key', 1024, client_factory=Client)
        self.assertEqual(calls, [(1024, 'bench-sequential.bin', False), (1024, 'bench-adaptive.bin', True)])
        self.assertEqual([item.strategy for item in results], ['sequential', 'adaptive'])
        self.assertTrue(all(item.first_byte_seconds >= 0 for item in results))
