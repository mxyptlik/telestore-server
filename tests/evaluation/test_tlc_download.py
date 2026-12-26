"""CI must download one fixed TLC file, checked against one digest everywhere."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_both_workflows_and_the_readme_name_the_same_tlc_file():
    pins = set()
    for name in ('checks.yml', 'evaluation-nightly.yml'):
        text = (ROOT / '.github' / 'workflows' / name).read_text(encoding='utf-8')
        version, = re.findall(r'releases/download/(v[\d.]+)/tla2tools\.jar', text)
        digest, = re.findall(r'"([0-9a-f]{64})  \.tools/tla2tools\.jar" \| sha256sum --check', text)
        pins.add((version, digest))
    (version, digest), = pins
    readme = (ROOT / 'specs' / 'README.md').read_text(encoding='utf-8')
    assert f'`tla2tools.jar` {version} (sha256\n`{digest}`)' in readme
    # The TLA+ project replaces the v1.8.0 file from time to time, which breaks CI.
    assert version != 'v1.8.0'
