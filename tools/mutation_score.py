#!/usr/bin/env python3
"""Compute the mutmut mutation score and compare it with the bar (default 70%).

    mutmut run
    python tools/mutation_score.py --mutmut --min 70

Score = (killed + timeout) / (killed + timeout + survived + no_tests). Mutants
with no covering test count against the score: an untested line is a gap, not
a neutral result. Exits 1 below the bar, and 2 if no mutant was tested at all
(mutmut stopped before it started, so there is no score to report).
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

STATS = Path('mutants') / 'mutmut-cicd-stats.json'


def score(stats: dict) -> tuple[float, int, int]:
    detected = stats.get('killed', 0) + stats.get('timeout', 0)
    considered = detected + stats.get('survived', 0) + stats.get('no_tests', 0)
    return (100.0 * detected / considered if considered else 0.0), detected, considered


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--mutmut', action='store_true', help='run "mutmut export-cicd-stats" first')
    parser.add_argument('--stats', type=Path, default=STATS)
    parser.add_argument('--min', type=float, default=70.0)
    args = parser.parse_args(argv)
    if args.mutmut:
        subprocess.run(['mutmut', 'export-cicd-stats'], check=True)
    stats = json.loads(args.stats.read_text(encoding='utf-8'))
    value, detected, considered = score(stats)
    if not considered:
        print(f'no score: none of the {stats.get("total", 0)} mutants was tested. '
              'mutmut stopped early; read the output of "mutmut run" for the reason.')
        return 2
    print(f'mutation score {value:.1f}% ({detected}/{considered} detected); bar {args.min:.0f}%')
    print(json.dumps(stats, sort_keys=True))
    return 0 if value >= args.min else 1


if __name__ == '__main__':
    sys.exit(main())
