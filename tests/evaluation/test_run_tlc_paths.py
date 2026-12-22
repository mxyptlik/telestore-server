"""tools/run_tlc.py starts Java in the model's folder, so the paths it was given must not depend on the caller's."""
import os
from pathlib import Path

from tools import run_tlc


def test_relative_tool_paths_survive_the_change_of_folder(tmp_path, monkeypatch):
    (tmp_path / 'tools').mkdir()
    for name in ('tla2tools.jar', 'java'):
        (tmp_path / 'tools' / name).touch()
    monkeypatch.chdir(tmp_path)
    assert run_tlc.find_jar(os.path.join('tools', 'tla2tools.jar')).is_absolute()
    assert Path(run_tlc.find_java(os.path.join('tools', 'java'))).is_absolute()
    assert run_tlc.find_java('java') == 'java'  # a bare name is still looked up on PATH
