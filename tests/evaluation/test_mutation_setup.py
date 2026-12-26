"""The nightly mutation job must really test something (docs/evaluation/PHILOSOPHY.md, L7)."""
import configparser
import json
from pathlib import Path

import pytest

from tools import mutation_score

ROOT = Path(__file__).resolve().parents[2]


def test_mutmut_copy_has_the_files_its_tests_need():
    # mutmut runs the tests in a copy that holds only the listed paths. Without the
    # root conftest.py, Django has no settings and every test fails to import.
    config = configparser.ConfigParser()
    config.read(ROOT / 'setup.cfg', encoding='utf-8')
    copied = config['mutmut']['also_copy'].split()
    assert 'conftest.py' in copied
    assert [path for path in copied if not (ROOT / path).exists()] == []


@pytest.mark.parametrize('stats, code, message', [
    ({'killed': 0, 'survived': 0, 'total': 3970}, 2, 'none of the 3970 mutants was tested'),
    ({'killed': 6, 'timeout': 1, 'survived': 2, 'no_tests': 1}, 0, 'mutation score 70.0% (7/10 detected)'),
    ({'killed': 6, 'survived': 4}, 1, 'mutation score 60.0% (6/10 detected)'),
])
def test_score_tells_nothing_tested_from_a_low_score(tmp_path, capsys, stats, code, message):
    path = tmp_path / 'stats.json'
    path.write_text(json.dumps(stats), encoding='utf-8')
    assert mutation_score.main(['--stats', str(path)]) == code
    assert message in capsys.readouterr().out
