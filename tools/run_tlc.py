#!/usr/bin/env python3
"""Run TLC on every model in specs/ and compare each result with what its .cfg expects.

Every ``specs/**/<Model>.cfg`` declares its expected outcome in a comment line::

    \\* EXPECT: pass
    \\* EXPECT: violation NoConcurrentOverlap

A spec ``Foo.tla`` is checked with every ``Foo*.cfg`` next to it (``Foo.cfg``,
``FooLiveness.cfg``, ``FooF1.cfg`` ...). Known-finding configs keep their
counterexample reproducible: if a fixed bug's config stops failing, the model
no longer describes the old behaviour and the run fails.

Usage::

    python tools/run_tlc.py                      # all models
    python tools/run_tlc.py --only Chunks.cfg    # one model
    python tools/run_tlc.py --json out.json      # also write stats for RESULTS.md
    python tools/run_tlc.py --skip-nightly       # what CI runs on every push

A config too slow for every push says so with a ``\\* RUN: nightly`` line; the
nightly workflow runs every model. New specs are picked up automatically.

Java and tla2tools.jar are found from --java/--jar, then $JAVA / $TLA2TOOLS_JAR,
then a .tools/ folder next to or above the repository, then java on PATH.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EXPECT = re.compile(r'^\\\*\s*EXPECT:\s*(pass|violation\s+(\S+))\s*$', re.M)
NIGHTLY = re.compile(r'^\\\*\s*RUN:\s*nightly\s*$', re.M)


def find_jar(explicit: str | None) -> Path:
    candidates = [explicit, os.environ.get('TLA2TOOLS_JAR'),
                  ROOT / '.tools' / 'tla2tools.jar', ROOT.parent / '.tools' / 'tla2tools.jar']
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            return Path(candidate)
    sys.exit('run_tlc: tla2tools.jar not found (use --jar or TLA2TOOLS_JAR)')


def find_java(explicit: str | None) -> str:
    if explicit:
        return explicit
    if os.environ.get('JAVA'):
        return os.environ['JAVA']
    for tools in (ROOT / '.tools', ROOT.parent / '.tools'):
        for java in sorted(tools.glob('jdk*/bin/java*')):
            if java.name in ('java', 'java.exe'):
                return str(java)
    if os.environ.get('JAVA_HOME'):
        return str(Path(os.environ['JAVA_HOME']) / 'bin' / 'java')
    found = shutil.which('java')
    if not found:
        sys.exit('run_tlc: java not found (use --java, JAVA or JAVA_HOME)')
    return found


def models(only: list[str], skip_nightly: bool = False, root: Path = ROOT) -> list[tuple[Path, Path]]:
    pairs = []
    for spec in sorted((root / 'specs').rglob('*.tla')):
        if '_TTrace_' in spec.name:
            continue
        for cfg in sorted(spec.parent.glob(f'{spec.stem}*.cfg')):
            if only and cfg.name not in only:
                continue
            if skip_nightly and NIGHTLY.search(cfg.read_text(encoding='utf-8')):
                continue
            pairs.append((spec, cfg))
    return pairs


def parse(output: str) -> dict:
    result: dict = {'outcome': 'error', 'violated': None}
    if 'Model checking completed. No error has been found.' in output:
        result['outcome'] = 'pass'
    elif match := re.search(r'Error: Invariant (\S+) is violated', output):
        result.update(outcome='violation', violated=match.group(1))
    elif match := re.search(r'Error: Action property (\S+) is violated', output):
        result.update(outcome='violation', violated=match.group(1))
    elif match := re.search(r'Error: Temporal property (\S+) was violated', output):
        result.update(outcome='violation', violated=match.group(1))
    elif 'Error: Temporal properties were violated.' in output:
        result.update(outcome='violation', violated='<temporal>')
    if match := re.search(r'([\d,]+) states generated, ([\d,]+) distinct states found', output):
        result['states_generated'] = int(match.group(1).replace(',', ''))
        result['distinct_states'] = int(match.group(2).replace(',', ''))
    if match := re.search(r'depth of the complete state graph search is (\d+)', output):
        result['depth'] = int(match.group(1))
    result['trace_length'] = len(re.findall(r'^State \d+:', output, flags=re.M)) or None
    return result


def run_model(java: str, jar: Path, spec: Path, cfg: Path, workers: str) -> dict:
    text = cfg.read_text(encoding='utf-8')
    declared = EXPECT.search(text)
    if not declared:
        return {'config': cfg.relative_to(ROOT).as_posix(), 'ok': False,
                'error': 'missing "\\* EXPECT: pass" or "\\* EXPECT: violation <Property>" line'}
    expected = ('pass', None) if declared.group(1) == 'pass' else ('violation', declared.group(2))
    with tempfile.TemporaryDirectory(prefix='tlc-') as metadir:
        command = [java, '-XX:+UseParallelGC', '-cp', str(jar), 'tlc2.TLC', '-workers', workers,
                   '-noGenerateSpecTE', '-metadir', metadir, '-config', cfg.name, spec.name]
        started = time.monotonic()
        completed = subprocess.run(command, cwd=spec.parent, capture_output=True, text=True, check=False)
        elapsed = round(time.monotonic() - started, 1)
    output = completed.stdout + completed.stderr
    result = parse(output)
    ok = (result['outcome'], result['violated']) == expected
    record = {'config': cfg.relative_to(ROOT).as_posix(), 'expected': ' '.join(filter(None, expected)),
              'ok': ok, 'seconds': elapsed, **result}
    if not ok:
        record['tail'] = output[-4000:]
    return record


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--only', action='append', default=[], help='run only this .cfg file name (repeatable)')
    parser.add_argument('--skip-nightly', action='store_true', help='skip configs marked "\\* RUN: nightly"')
    parser.add_argument('--java')
    parser.add_argument('--jar')
    parser.add_argument('--workers', default='auto')
    parser.add_argument('--json', type=Path, help='write the results to this file')
    args = parser.parse_args(argv)
    java, jar = find_java(args.java), find_jar(args.jar)
    pairs = models(args.only, args.skip_nightly)
    if not pairs:
        print('run_tlc: no models found')
        return 1
    results = []
    for spec, cfg in pairs:
        record = run_model(java, jar, spec, cfg, args.workers)
        results.append(record)
        stats = (f"{record.get('distinct_states', '?')} distinct states, depth {record.get('depth', '?')}, "
                 f"{record.get('seconds', '?')} s")
        got = record.get('outcome', 'error') + (f" {record['violated']}" if record.get('violated') else '')
        print(f"{'OK  ' if record['ok'] else 'FAIL'} {record['config']}: expected {record.get('expected', '?')}, "
              f"got {got} ({stats})")
        if not record['ok']:
            print(record.get('error') or record.get('tail', ''))
    if args.json:
        args.json.write_text(json.dumps(results, indent=2), encoding='utf-8')
    return 0 if all(item['ok'] for item in results) else 1


if __name__ == '__main__':
    sys.exit(main())
