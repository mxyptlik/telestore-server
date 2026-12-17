import json
import shlex
from pathlib import Path
from runpy import run_path


ROOT = Path(__file__).resolve().parents[2]


def test_procfile_uses_lf_in_windows_exports():
    attributes = (ROOT / '.gitattributes').read_text().splitlines()
    assert any(line.split() == ['/Procfile', 'text', 'eol=lf'] for line in attributes)


def test_packaged_web_commands_allow_time_to_finalize_large_uploads():
    procfile_web = next(
        line for line in (ROOT / "Procfile").read_text().splitlines() if line.startswith("web:")
    )
    docker_command = next(
        line for line in (ROOT / "Dockerfile").read_text().splitlines() if line.startswith("CMD ")
    )

    config_path = 'deploy/gunicorn.conf.py'
    for command in (shlex.split(procfile_web), json.loads(docker_command.removeprefix("CMD "))):
        assert command[command.index('--config') + 1] == config_path

    config = run_path(str(ROOT / config_path))
    assert config['worker_class'] == 'gthread'
    assert config['threads'] >= 2
    assert config['timeout'] == 600
