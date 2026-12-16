import json
import shlex
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]


def test_packaged_web_commands_allow_time_to_finalize_large_uploads():
    procfile_web = next(
        line for line in (ROOT / "Procfile").read_text().splitlines() if line.startswith("web:")
    )
    docker_command = next(
        line for line in (ROOT / "Dockerfile").read_text().splitlines() if line.startswith("CMD ")
    )

    for command in (shlex.split(procfile_web), json.loads(docker_command.removeprefix("CMD "))):
        assert command[command.index("--timeout") + 1] == "600"
