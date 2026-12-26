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
    python tools/run_tlc.py --heap 3g --workers 2 --timeout 3600   # limits per model
    python tools/run_tlc.py --list-nightly       # JSON list of nightly configs (CI matrix)

A model that hits --timeout is reported as INCOMPLETE with the last progress TLC
printed. That is a failure of the run, never a pass: the state space was not
exhausted.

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


PROGRESS = re.compile(r'^Progress\((\d+)\) at .*?: ([\d,]+) states generated.*?, ([\d,]+) distinct states found'
                      r'.*?, ([\d,]+) states left on queue', re.M)


def find_jar(explicit: str | None) -> Path:
    candidates = [explicit, os.environ.get('TLA2TOOLS_JAR'),
                  ROOT / '.tools' / 'tla2tools.jar', ROOT.parent / '.tools' / 'tla2tools.jar']
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            return Path(candidate).resolve()  # TLC runs in the model's folder
    sys.exit('run_tlc: tla2tools.jar not found (use --jar or TLA2TOOLS_JAR)')


def find_java(explicit: str | None) -> str:
    chosen = explicit or os.environ.get('JAVA')
    if chosen:
        # A path must survive the change of folder; a bare name is looked up on PATH.
        return str(Path(chosen).resolve()) if Path(chosen).is_file() else chosen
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


def temporal_properties(cfg_text: str) -> list[str]:
    """Names listed under PROPERTY or PROPERTIES in a .cfg."""
    names, listing = [], False
    for token in re.sub(r'\\\*.*', '', cfg_text).split():
        if token.isupper() and len(token) > 3:  # a cfg keyword such as PROPERTY or CHECK_DEADLOCK
            listing = token in ('PROPERTY', 'PROPERTIES')
        elif listing:
            names.append(token)
    return names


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
    if 'distinct_states' not in result and (progress := PROGRESS.findall(output)):
        depth, generated, distinct, queued = (int(item.replace(',', '')) for item in progress[-1])
        result.update(states_generated=generated, distinct_states=distinct, depth=depth, queued=queued)
    result['trace_length'] = len(re.findall(r'^State \d+:', output, flags=re.M)) or None
    return result


def run_model(java: str, jar: Path, spec: Path, cfg: Path, workers: str,
              heap: str | None = None, timeout: float | None = None) -> dict:
    text = cfg.read_text(encoding='utf-8')
    declared = EXPECT.search(text)
    if not declared:
        return {'config': cfg.relative_to(ROOT).as_posix(), 'ok': False,
                'error': 'missing "\\* EXPECT: pass" or "\\* EXPECT: violation <Property>" line'}
    expected = ('pass', None) if declared.group(1) == 'pass' else ('violation', declared.group(2))
    with tempfile.TemporaryDirectory(prefix='tlc-') as metadir:
        command = [java, *([f'-Xmx{heap}'] if heap else []), '-XX:+UseParallelGC', '-cp', str(jar), 'tlc2.TLC', '-workers', workers,
                   '-metadir', metadir, '-config', cfg.name, spec.name]
        started = time.monotonic()
        timed_out = False
        # A file, not a pipe, so the progress lines survive a timeout.
        with open(Path(metadir) / 'tlc.log', 'w+', encoding='utf-8', errors='replace') as log:
            try:
                subprocess.run(command, cwd=spec.parent, stdout=log, stderr=subprocess.STDOUT, check=False,
                               timeout=timeout)
            except subprocess.TimeoutExpired:  # subprocess.run has killed TLC
                timed_out = True
            log.seek(0)
            output = log.read()
        elapsed = round(time.monotonic() - started, 1)
    result = parse(output)
    # TLC 1.7.4 does not name a violated temporal property. With only one in the
    # config there is no doubt which; with more, the result stays '<temporal>'.
    if result['violated'] == '<temporal>' and len(names := temporal_properties(text)) == 1:
        result['violated'] = names[0]
    if timed_out and result['outcome'] == 'error':
        result['outcome'] = 'incomplete'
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
    parser.add_argument('--heap', help='maximum Java heap, e.g. 3g (default: the JVM decides)')
    parser.add_argument('--timeout', type=float, help='stop each model after this many seconds (reported INCOMPLETE)')
    parser.add_argument('--list-nightly', action='store_true', help='print the nightly configs as JSON and exit')
    parser.add_argument('--json', type=Path, help='write the results to this file')
    args = parser.parse_args(argv)
    if args.list_nightly:
        fast = {cfg for _, cfg in models(args.only, skip_nightly=True)}
        print(json.dumps([cfg.name for _, cfg in models(args.only) if cfg not in fast]))
        return 0
    java, jar = find_java(args.java), find_jar(args.jar)
    pairs = models(args.only, args.skip_nightly)
    if not pairs:
        print('run_tlc: no models found')
        return 1
    results = []
    for spec, cfg in pairs:
        record = run_model(java, jar, spec, cfg, args.workers, args.heap, args.timeout)
        results.append(record)
        stats = (f"{record.get('distinct_states', '?')} distinct states, depth {record.get('depth', '?')}, "
                 f"{record.get('seconds', '?')} s"
                 + (f", {record['queued']} still queued" if 'queued' in record else '')
                 + (f", trace of {record['trace_length']} states" if record.get('trace_length') else ''))
        got = record.get('outcome', 'error') + (f" {record['violated']}" if record.get('violated') else '')
        print(f"{'OK  ' if record['ok'] else 'FAIL'} {record['config']}: expected {record.get('expected', '?')}, "
              f"got {got} ({stats})")
        sys.stdout.flush()
        if not record['ok']:
            print(record.get('error') or record.get('tail', ''))
    if args.json:
        args.json.write_text(json.dumps(results, indent=2), encoding='utf-8')
    return 0 if all(item['ok'] for item in results) else 1


if __name__ == '__main__':
    sys.exit(main())
