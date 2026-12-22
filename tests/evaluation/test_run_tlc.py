"""Tests for tools/run_tlc.py model selection and output parsing (no Java needed)."""
from pathlib import Path

from tools import run_tlc

ROOT = Path(__file__).resolve().parents[2]


def write(root: Path, relative: str, text: str) -> None:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding='utf-8')


def test_every_spec_config_is_found_and_nightly_ones_can_be_skipped(tmp_path):
    write(tmp_path, 'specs/a/Foo.tla', '')
    write(tmp_path, 'specs/a/Foo.cfg', '\\* EXPECT: pass\n')
    write(tmp_path, 'specs/a/FooBig.cfg', '\\* EXPECT: pass\n\\* RUN: nightly\n')
    write(tmp_path, 'specs/b/Parts.tla', '')
    write(tmp_path, 'specs/b/Parts.cfg', '\\* EXPECT: pass\n')
    write(tmp_path, 'specs/b/Foo_TTrace_1.tla', '')
    names = lambda pairs: sorted(cfg.name for _spec, cfg in pairs)  # noqa: E731
    assert names(run_tlc.models([], root=tmp_path)) == ['Foo.cfg', 'FooBig.cfg', 'Parts.cfg']
    assert names(run_tlc.models([], skip_nightly=True, root=tmp_path)) == ['Foo.cfg', 'Parts.cfg']
    assert names(run_tlc.models(['Parts.cfg'], root=tmp_path)) == ['Parts.cfg']


def test_the_repository_ci_set_excludes_only_nightly_configs():
    every = {cfg.name for _spec, cfg in run_tlc.models([])}
    ci = {cfg.name for _spec, cfg in run_tlc.models([], skip_nightly=True)}
    assert 'Chunks.cfg' in ci and 'ChunksF1Safe.cfg' in every - ci


def test_parse_reads_outcome_and_statistics():
    passed = run_tlc.parse('1,234 states generated, 567 distinct states found, 0 states left on queue.\n'
                           'The depth of the complete state graph search is 12.\n'
                           'Model checking completed. No error has been found.\n')
    assert passed == {'outcome': 'pass', 'violated': None, 'states_generated': 1234, 'distinct_states': 567,
                      'depth': 12, 'trace_length': None}
    failed = run_tlc.parse('Error: Invariant NoConcurrentOverlap is violated.\nState 1: <Initial>\nState 2: <A>\n')
    assert (failed['outcome'], failed['violated'], failed['trace_length']) == ('violation', 'NoConcurrentOverlap', 2)
