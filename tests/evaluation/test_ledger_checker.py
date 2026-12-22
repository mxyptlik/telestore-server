"""Tests for tools/check_invariant_ledger.py, run against small fixture repositories."""
import json
import textwrap
from pathlib import Path

import pytest

from tools import check_invariant_ledger as checker

ROOT = Path(__file__).resolve().parents[2]

RULE = """
- id: {id}
  rule: A rule.
  area: {area}
  tier: {tier}
  design: {design}
  monitor: {monitor}
  added: "test"
  status: {status}
  escapes: []
"""

SPEC = """---- MODULE Demo ----
VARIABLE x
Init == x = 0
\\* Commented == TRUE
(* Hidden == TRUE *)
Safe == x >= 0
Live == <>(x = 1)
Unchecked(n) == x < n
====
"""


def write(root: Path, relative: str, text: str) -> None:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(text), encoding='utf-8')


def rule(id='INV-DEM-001', area='uploads', tier='A', design='[specs/demo/Demo.tla#Safe]',
         monitor='demo_monitor', status='active'):
    return RULE.format(id=id, area=area, tier=tier, design=design, monitor=monitor, status=status)


@pytest.fixture
def repo(tmp_path):
    write(tmp_path, 'specs/demo/Demo.tla', SPEC)
    write(tmp_path, 'specs/demo/Demo.cfg', '\\* EXPECT: pass\nINIT Init\nINVARIANT Safe\nPROPERTY Live\n')
    write(tmp_path, 'core/invariant_monitors.py', '@monitor("demo_monitor", "INV-DEM-001")\ndef check(): pass\n')
    write(tmp_path, 'tests/test_demo.py', '''
        import pytest

        @pytest.mark.invariant("INV-DEM-001")
        def test_rule():
            pass
    ''')
    write(tmp_path, 'docs/evaluation/ledger/demo.yaml', rule())
    return tmp_path


def run(root):
    report, summary = checker.run(root)
    return report, summary


def test_clean_ledger_passes_and_reports_layers(repo):
    report, summary = run(repo)
    assert report.errors == [] and report.warnings == []
    row = summary['rules'][0]
    assert row['tests'] == 1 and row['layers'] == ['L2', 'L3', 'L9']
    assert summary['by_tier']['A']['layer_coverage_percent']['L2'] == 100.0


def test_cli_exit_codes_and_json(repo, capsys):
    assert checker.main(['--root', str(repo), '--json']) == 0
    assert json.loads(capsys.readouterr().out)['totals']['tagged_tests'] == 1
    write(repo, 'docs/evaluation/ledger/demo.yaml', rule(id='INV-bad-1'))
    assert checker.main(['--root', str(repo)]) == 1
    assert 'malformed id' in capsys.readouterr().out


def test_duplicate_ids_are_rejected(repo):
    write(repo, 'docs/evaluation/ledger/other.yaml', rule())
    report, _ = run(repo)
    assert any('duplicate id' in error for error in report.errors)


@pytest.mark.parametrize('field,expected', [
    ('design', 'no design property'), ('monitor', 'no monitor'), ('test', 'no tagged test'),
])
def test_active_tier_a_rule_needs_design_test_and_monitor(repo, field, expected):
    if field == 'design':
        write(repo, 'docs/evaluation/ledger/demo.yaml', rule(design='[]'))
    elif field == 'monitor':
        write(repo, 'docs/evaluation/ledger/demo.yaml', rule(monitor='null'))
    else:
        (repo / 'tests/test_demo.py').unlink()
    report, _ = run(repo)
    assert any(expected in error for error in report.errors)


def test_tier_b_planned_and_retired_rules_have_no_layer_requirements(repo):
    write(repo, 'docs/evaluation/ledger/demo.yaml', rule(tier='B', design='[]', monitor='null')
          + rule(id='INV-DEM-002', design='[]', monitor='null', status='planned')
          + rule(id='INV-DEM-003', design='[]', monitor='null', status='retired'))
    report, _ = run(repo)
    assert report.errors == []


def test_unknown_tag_and_non_literal_mark_are_errors(repo):
    write(repo, 'tests/test_other.py', '''
        import pytest
        from pytest import mark
        RULE = "INV-DEM-001"

        @mark.invariant("INV-XYZ-404")
        def test_unknown():
            pass

        @pytest.mark.invariant(RULE)
        def test_dynamic():
            pass
    ''')
    report, _ = run(repo)
    assert any('INV-XYZ-404, which is not in the ledger' in error for error in report.errors)
    assert any('string literals' in error for error in report.errors)


def test_marks_on_classes_assignments_and_several_ids_are_found(repo):
    write(repo, 'docs/evaluation/ledger/demo.yaml', rule() + rule(id='INV-DEM-002', tier='B'))
    write(repo, 'sdk/python/tests/test_sdk.py', '''
        import pytest
        from hypothesis.stateful import RuleBasedStateMachine

        class Machine(RuleBasedStateMachine):
            pass

        TestMachine = pytest.mark.invariant("INV-DEM-001", "INV-DEM-002")(Machine.TestCase)

        @pytest.mark.invariant("INV-DEM-002")
        class TestGroup:
            def test_a(self):
                pass
    ''')
    _, summary = run(repo)
    rows = {row['id']: row for row in summary['rules']}
    assert rows['INV-DEM-001']['tests'] == 2
    assert rows['INV-DEM-002']['tests'] == 2
    assert 'L4' in rows['INV-DEM-002']['layers']


def test_a_file_counts_for_every_layer_its_tools_serve(repo):
    """A Hypothesis state machine driving a fake provider is both L4 and L5."""
    write(repo, 'tests/test_machine.py', """
        import pytest
        from hypothesis.stateful import RuleBasedStateMachine
        from tests.support.fake_telegram import FakeTelegram

        @pytest.mark.invariant("INV-DEM-001")
        class MachineTests:
            pass
    """)
    _report, summary = run(repo)
    assert {'L4', 'L5'} <= set(summary['rules'][0]['layers'])


def test_vitest_tags_in_test_names_count_and_comments_do_not(repo):
    write(repo, 'frontend/tests/lib/demo.test.ts', '''
        import fc from 'fast-check';
        // [INV-XYZ-999] in a comment is not a tag
        describe('adaptive controller [INV-DEM-001]', () => {
          it.each([[1], [2]])('case %s [INV-DEM-001]', () => {});
          it(`template name [INV-DEM-001]`, () => {});
        });
    ''')
    report, summary = run(repo)
    assert report.errors == []
    row = summary['rules'][0]
    assert row['tests'] == 4 and 'L4' in row['layers']


def test_missing_spec_property_and_unchecked_property(repo):
    write(repo, 'docs/evaluation/ledger/demo.yaml', rule(
        design='[specs/demo/Demo.tla#Missing, specs/demo/Nope.tla#Safe, specs/demo/Demo.tla#Hidden,'
               ' specs/demo/Demo.tla#Commented, specs/demo/Demo.tla#Unchecked, NoHash]'))
    report, _ = run(repo)
    errors = '\n'.join(report.errors)
    assert 'Missing is not defined' in errors
    assert 'Nope.tla does not exist' in errors
    assert 'Hidden is not defined' in errors and 'Commented is not defined' in errors
    assert "must look like" in errors
    assert 'Unchecked is defined but no passing model' in errors


def test_only_passing_configs_of_the_same_spec_count_as_checking_a_property(repo):
    """A counterexample config, or another spec's config, does not show the property holds."""
    write(repo, 'docs/evaluation/ledger/demo.yaml', rule(design='[specs/demo/Demo.tla#Unchecked]'))
    write(repo, 'specs/demo/DemoBug.cfg', '\\* EXPECT: violation Unchecked\nINVARIANT Unchecked\n')
    write(repo, 'specs/demo/Other.cfg', '\\* EXPECT: pass\nINVARIANT Unchecked\n')
    write(repo, 'specs/demo/DemoNoExpect.cfg', 'INVARIANT Unchecked\n')
    report, _ = run(repo)
    assert any('Unchecked is defined but no passing model' in error for error in report.errors)
    write(repo, 'specs/demo/DemoSmall.cfg', '\\* EXPECT: pass\nINVARIANT Unchecked\n')
    report, _ = run(repo)
    assert report.errors == []


def test_planned_entries_must_point_to_a_file_naming_the_rule(repo):
    write(repo, 'docs/evaluation/ledger/demo.yaml', rule(design='[planned:docs/plan.md]', monitor='planned:docs/plan.md'))
    report, _ = run(repo)
    assert sum('missing file' in error for error in report.errors) == 2
    write(repo, 'docs/plan.md', 'nothing here')
    report, _ = run(repo)
    assert sum('does not mention INV-DEM-001' in error for error in report.errors) == 2
    write(repo, 'docs/plan.md', '| INV-DEM-001 | later |')
    report, summary = run(repo)
    assert report.errors == []
    assert summary['rules'][0]['monitor_planned'] and summary['rules'][0]['design_planned']


def test_unregistered_monitor_and_unknown_area_warn_and_strict_fails(repo, capsys):
    write(repo, 'docs/evaluation/ledger/demo.yaml', rule(monitor='nobody_wrote_this', area='parts-ish'))
    report, _ = run(repo)
    assert report.errors == []
    assert len(report.warnings) == 2
    assert checker.main(['--root', str(repo)]) == 0
    assert checker.main(['--root', str(repo), '--strict']) == 1
    capsys.readouterr()


def test_a_new_area_file_from_another_stage_does_not_break_the_check(repo):
    """Stage 2 adds ledger/parts.yaml with its own area and spec; unknown pieces only warn."""
    write(repo, 'specs/upload/Parts.tla', '---- MODULE Parts ----\nReadyImpliesComplete == TRUE\n====\n')
    write(repo, 'specs/upload/Parts.cfg', '\\* EXPECT: pass\nINVARIANT ReadyImpliesComplete\n')
    write(repo, 'docs/evaluation/ledger/parts.yaml', rule(
        id='INV-PRT-001', area='parts', design='[specs/upload/Parts.tla#ReadyImpliesComplete]',
        monitor='ready_files_have_all_parts'))
    write(repo, 'tests/test_parts.py', 'import pytest\n\n@pytest.mark.invariant("INV-PRT-001")\ndef test_p():\n    pass\n')
    report, summary = run(repo)
    assert report.errors == []
    assert any('ready_files_have_all_parts' in warning for warning in report.warnings)
    assert summary['totals']['rules'] == 2


def test_broken_yaml_and_wrong_shapes_are_reported_not_raised(repo):
    write(repo, 'docs/evaluation/ledger/broken.yaml', 'key: [unclosed')
    write(repo, 'docs/evaluation/ledger/mapping.yaml', 'id: INV-DEM-009\n')
    write(repo, 'docs/evaluation/ledger/items.yaml', '- just a string\n- id: INV-DEM-010\n  design: oops\n  monitor: 3\n')
    write(repo, 'tests/test_syntax.py', 'def broken(:\n')
    report, _ = run(repo)
    errors = '\n'.join(report.errors)
    assert 'broken.yaml: cannot be parsed' in errors
    assert 'mapping.yaml: must be a YAML list' in errors
    assert 'each rule must be a mapping' in errors
    assert "missing field 'rule'" in errors
    assert 'design must be a list' in errors and 'monitor must be a check name' in errors
    assert 'test_syntax.py: cannot be parsed' in errors



def test_the_real_ledger_passes():
    """The repository's own ledger is consistent (the same check CI runs)."""
    report, summary = run(ROOT)
    assert report.errors == [], '\n'.join(report.errors)
    assert summary['totals']['active'] >= 22
