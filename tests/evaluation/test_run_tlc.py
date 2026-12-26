"""Tests for tools/run_tlc.py model selection and output parsing (no Java needed)."""
import json
import re
from pathlib import Path

import pytest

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


def test_an_interrupted_run_keeps_its_progress_and_is_never_a_pass(tmp_path, monkeypatch):
    write(tmp_path, 'specs/a/Foo.tla', '')
    write(tmp_path, 'specs/a/Foo.cfg', '\\* EXPECT: pass\n')

    def killed(command, *, stdout, timeout, **_kwargs):
        stdout.write('Progress(7) at 2026-12-22 20:07:33: 1,903 states generated (872 s/min), '
                     '427 distinct states found (176 ds/min), 71 states left on queue.\n')
        raise run_tlc.subprocess.TimeoutExpired(command, timeout)

    monkeypatch.setattr(run_tlc, 'ROOT', tmp_path)
    monkeypatch.setattr(run_tlc.subprocess, 'run', killed)
    record = run_tlc.run_model('java', Path('x.jar'), tmp_path / 'specs/a/Foo.tla', tmp_path / 'specs/a/Foo.cfg',
                               'auto', '3g', 5)
    assert (record['ok'], record['outcome']) == (False, 'incomplete')
    assert (record['depth'], record['states_generated'], record['distinct_states'], record['queued']) == (7, 1903, 427, 71)


def test_list_nightly_is_the_complement_of_the_ci_set(capsys):
    assert run_tlc.main(['--list-nightly']) == 0
    nightly = set(json.loads(capsys.readouterr().out))
    every = {cfg.name for _spec, cfg in run_tlc.models([])}
    ci = {cfg.name for _spec, cfg in run_tlc.models([], skip_nightly=True)}
    assert nightly == every - ci and nightly


def test_every_split_upload_guard_has_an_ablation_that_must_fail():
    """Each Bug named in Parts.tla has a config, so the model is shown to catch it on every push."""
    spec = (ROOT / 'specs/upload/Parts.tla').read_text(encoding='utf-8')
    bugs = set(re.findall(r'"(\w+)"', spec.split('Bugs == {')[1].split('}')[0])) - {'none'}
    expected = {}
    for path in (ROOT / 'specs/upload').glob('Parts_*.cfg'):
        text = path.read_text(encoding='utf-8')
        bug = re.search(r'Bug = "(\w+)"', text).group(1)
        if bug != 'none':
            expected[bug] = run_tlc.EXPECT.search(text).group(1)
    assert set(expected) == bugs
    assert {bug for bug, outcome in expected.items() if outcome == 'pass'} == {'no_lease_check'}


@pytest.mark.parametrize('properties, violated, ok', [
    ('PROPERTY Done\nCHECK_DEADLOCK FALSE\n', 'Done', True),
    ('PROPERTY\n    Other \\* not Done\nCHECK_DEADLOCK FALSE\n', 'Other', False),
    ('PROPERTIES\n    Done\n    Other\nCHECK_DEADLOCK FALSE\n', '<temporal>', False),
])
def test_an_unnamed_temporal_violation_is_named_only_when_there_is_no_doubt(
        tmp_path, monkeypatch, properties, violated, ok):
    write(tmp_path, 'specs/a/Foo.tla', '')
    write(tmp_path, 'specs/a/Foo.cfg', '\\* EXPECT: violation Done\nINVARIANTS\n    TypeOK\n' + properties)
    monkeypatch.setattr(run_tlc, 'ROOT', tmp_path)
    monkeypatch.setattr(run_tlc.subprocess, 'run',
                        lambda command, *, stdout, **_: stdout.write('Error: Temporal properties were violated.\n'))
    record = run_tlc.run_model('java', Path('x.jar'), tmp_path / 'specs/a/Foo.tla', tmp_path / 'specs/a/Foo.cfg', 'auto')
    assert (record['violated'], record['ok']) == (violated, ok)
