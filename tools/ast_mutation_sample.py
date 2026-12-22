#!/usr/bin/env python3
"""A local stand-in for mutmut where it cannot run (native Windows): mutate one module, run its tests.

    python tools/ast_mutation_sample.py files/parts/layout.py --tests tests/files/test_parts_reads.py
    python tools/ast_mutation_sample.py files/parts/pipeline.py --sample 20 --seed 1 --tests tests/files/test_parts_flow.py

One mutation at a time: comparison and arithmetic operators, and/or, dropped
``not``, integer constants + 1, True/False, ``return x`` to ``return None``.
The committed tree (HEAD) is copied to a temporary folder first, so the working
tree is never modified. A timeout counts as detected, as in mutmut, but is
reported separately: on a busy machine it may only mean slow. The limit is 10
times the unmodified run, at least 60 s.

This is NOT mutmut: fewer operators, optionally a random sample. Label its
numbers as such; the nightly job produces the real score.
"""
from __future__ import annotations

import argparse
import ast
import io
import os
import random
import subprocess
import sys
import tarfile
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SWAPS = {
    ast.Lt: ast.LtE, ast.LtE: ast.Lt, ast.Gt: ast.GtE, ast.GtE: ast.Gt, ast.Eq: ast.NotEq, ast.NotEq: ast.Eq,
    ast.In: ast.NotIn, ast.NotIn: ast.In, ast.Is: ast.IsNot, ast.IsNot: ast.Is,
    ast.Add: ast.Sub, ast.Sub: ast.Add, ast.Mult: ast.FloorDiv, ast.FloorDiv: ast.Mult, ast.And: ast.Or, ast.Or: ast.And,
}


def mutate(node: ast.AST, apply: bool) -> str | None:
    """Describe the mutation of this node (and perform it if ``apply``); None if there is none."""
    if isinstance(node, ast.Compare) and type(node.ops[0]) in SWAPS:
        old, new = type(node.ops[0]), SWAPS[type(node.ops[0])]
        if apply:
            node.ops[0] = new()
        return f'{old.__name__} -> {new.__name__}'
    if isinstance(node, (ast.BinOp, ast.BoolOp)) and type(node.op) in SWAPS:
        old, new = type(node.op), SWAPS[type(node.op)]
        if apply:
            node.op = new()
        return f'{old.__name__} -> {new.__name__}'
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
        if apply:
            node.operand = ast.UnaryOp(ast.Not(), node.operand)
        return 'drop not'
    if isinstance(node, ast.Constant) and type(node.value) in (bool, int):
        old = node.value
        new = (not old) if isinstance(old, bool) else old + 1
        if apply:
            node.value = new
        return f'{old} -> {new}'
    if isinstance(node, ast.Return) and node.value is not None and not (
            isinstance(node.value, ast.Constant) and node.value.value is None):
        if apply:
            node.value = ast.Constant(None)
        return 'return None'
    return None


def mutants(source: str) -> list[tuple[int, str, int]]:
    """(line, description, node index) for every mutation inside a function."""
    tree = ast.parse(source)
    inside = {id(child) for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
              for statement in node.body for child in ast.walk(statement)}
    found = []
    for index, node in enumerate(ast.walk(tree)):
        if id(node) not in inside or (what := mutate(node, apply=False)) is None:
            continue
        found.append((node.lineno, what, index))
    return found


def mutated_source(source: str, index: int) -> str:
    tree = ast.parse(source)
    mutate(list(ast.walk(tree))[index], apply=True)
    return ast.unparse(tree)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('module')
    parser.add_argument('--tests', nargs='+', required=True)
    parser.add_argument('--sample', type=int, help='test only this many mutants, chosen with --seed')
    parser.add_argument('--seed', type=int, default=1)
    args = parser.parse_args(argv)
    archive = subprocess.run(['git', 'archive', 'HEAD'], cwd=ROOT, capture_output=True, check=True).stdout
    with tempfile.TemporaryDirectory(prefix='ast-mutants-') as folder:
        with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
            tar.extractall(folder)  # our own commit, so its paths are trusted
        target = Path(folder) / args.module
        original = target.read_text(encoding='utf-8')
        environment = {**os.environ, 'HYPOTHESIS_PROFILE': 'dev', 'PYTHONDONTWRITEBYTECODE': '1'}

        def outcome(timeout=None) -> str:
            try:
                passed = subprocess.run([sys.executable, '-m', 'pytest', '-q', '-x', '-p', 'no:cacheprovider', *args.tests],
                                      cwd=folder, env=environment, capture_output=True, timeout=timeout,
                                      check=False).returncode == 0
            except subprocess.TimeoutExpired:
                return 'timeout'
            return 'survived' if passed else 'killed'

        started = time.monotonic()
        if outcome() != 'survived':
            print('the tests fail on the unmodified module; nothing measured')
            return 2
        limit = max(60.0, 10 * (time.monotonic() - started))
        every = mutants(original)
        chosen = every
        if args.sample and args.sample < len(every):
            chosen = sorted(random.Random(args.seed).sample(every, args.sample), key=lambda item: item[0])
        counts = {'killed': 0, 'timeout': 0, 'survived': 0}
        for line, what, index in chosen:
            target.write_text(mutated_source(original, index), encoding='utf-8')
            result = outcome(limit)
            counts[result] += 1
            if result != 'killed':
                print(f'{result.upper()} {args.module}:{line} {what}: {original.splitlines()[line - 1].strip()}', flush=True)
    detected = counts['killed'] + counts['timeout']
    print(f'{args.module}: {detected}/{len(chosen)} detected ({100 * detected / max(1, len(chosen)):.1f}%; '
          f"{counts['killed']} killed, {counts['timeout']} timed out, {counts['survived']} survived), "
          f'{len(every)} mutants possible. AST sample, not a mutmut score.')
    return 0


if __name__ == '__main__':
    sys.exit(main())
