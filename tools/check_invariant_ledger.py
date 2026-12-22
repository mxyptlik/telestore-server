#!/usr/bin/env python3
"""Check the Invariant Ledger against the specs, tests and monitors that enforce it.

Usage (from the repository root)::

    python tools/check_invariant_ledger.py            # human report, exit 1 on violations
    python tools/check_invariant_ledger.py --json     # machine-readable report for metrics
    python tools/check_invariant_ledger.py --strict   # warnings fail the run too

The rules it enforces are listed in docs/evaluation/ledger/README.md. It needs
only the standard library and PyYAML, and it never imports test modules: pytest
marks are found by parsing source files, vitest tags by matching test names.
"""
from __future__ import annotations

import argparse
import ast
import json
import re
import sys
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

try:
    import yaml
except ImportError:  # pragma: no cover - exercised only on a broken environment
    print('check_invariant_ledger: PyYAML is required (pip install PyYAML)', file=sys.stderr)
    sys.exit(2)

ID_PATTERN = re.compile(r'^INV-[A-Z]{2,5}-\d{3}$')
TAG_PATTERN = re.compile(r'\[(INV-[A-Z]{2,5}-\d{3})\]')
KNOWN_AREAS = {'uploads', 'parts', 'deletion', 'access', 'sharing', 'compat', 'observability', 'operations'}
TIERS = {'A', 'B', 'C'}
STATUSES = {'active', 'planned', 'retired'}
REQUIRED_FIELDS = ('id', 'rule', 'area', 'tier', 'design', 'monitor', 'added', 'status', 'escapes')
OPTIONAL_FIELDS = {'note'}
PLANNED_PREFIX = 'planned:'
PY_TEST_DIRS = ('tests', 'sdk/python/tests')
JS_TEST_GLOBS = ('frontend/tests/**/*.test.ts', 'frontend/tests/**/*.test.tsx',
                 'frontend/src/**/*.test.ts', 'frontend/src/**/*.test.tsx')
MONITOR_REGISTRY_GLOBS = ('core/invariant_monitors.py', '*/invariant_monitors.py')
MONITOR_DECORATOR = re.compile(r'''@monitor\(\s*['"]([a-z0-9_]+)['"]''')
# vitest names: describe('...'), it.each(...)('...'), test.concurrent("..."), it(`...`)
JS_TEST_CALL = re.compile(r'''\b(?:describe|it|test)(?:\.[A-Za-z]+)*(?:\([^()]*\))?\(\s*(['"`])((?:\\.|(?!\1).)*)\1''', re.S)
LAYERS = ('L2', 'L3', 'L4', 'L5', 'L6', 'L9')


@dataclass
class Tag:
    rule_id: str
    file: str
    line: int
    test: str
    layers: tuple[str, ...]  # a file can serve several layers (a state machine on a fake provider: L4 and L5)


@dataclass
class Report:
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def error(self, message: str) -> None:
        self.errors.append(message)

    def warn(self, message: str) -> None:
        self.warnings.append(message)


# ---------------------------------------------------------------------------
# Loading the ledger
# ---------------------------------------------------------------------------

def load_ledger(ledger_dir: Path, report: Report) -> list[dict]:
    rules: list[dict] = []
    files = sorted(ledger_dir.glob('*.yaml')) + sorted(ledger_dir.glob('*.yml'))
    if not files:
        report.error(f'no ledger files found in {ledger_dir}')
    for path in files:
        try:
            data = yaml.safe_load(path.read_text(encoding='utf-8'))
        except (OSError, yaml.YAMLError) as exc:
            report.error(f'{path.name}: cannot be parsed: {exc}')
            continue
        if data is None:
            continue
        if not isinstance(data, list):
            report.error(f'{path.name}: must be a YAML list of rules')
            continue
        for index, entry in enumerate(data):
            if not isinstance(entry, dict):
                report.error(f'{path.name}[{index}]: each rule must be a mapping')
                continue
            rules.append({**entry, '_file': path.name, '_index': index})
    return rules


def validate_entries(rules: list[dict], report: Report) -> dict[str, dict]:
    by_id: dict[str, dict] = {}
    for rule in rules:
        where = f"{rule['_file']}[{rule['_index']}]"
        rule_id = rule.get('id')
        if not isinstance(rule_id, str) or not ID_PATTERN.match(rule_id):
            report.error(f'{where}: malformed id {rule_id!r} (expected INV-<AREA>-<NNN>)')
            continue
        where = f"{rule['_file']}:{rule_id}"
        if rule_id in by_id:
            report.error(f"{where}: duplicate id (also in {by_id[rule_id]['_file']})")
            continue
        by_id[rule_id] = rule
        for name in REQUIRED_FIELDS:
            if name not in rule:
                report.error(f'{where}: missing field {name!r}')
        for name in rule:
            if not name.startswith('_') and name not in REQUIRED_FIELDS and name not in OPTIONAL_FIELDS:
                report.warn(f'{where}: unknown field {name!r}')
        if not isinstance(rule.get('rule'), str) or not rule.get('rule', '').strip():
            report.error(f'{where}: rule text is empty')
        if rule.get('tier') not in TIERS:
            report.error(f"{where}: tier must be one of A, B, C (got {rule.get('tier')!r})")
        if rule.get('status') not in STATUSES:
            report.error(f"{where}: status must be active, planned or retired (got {rule.get('status')!r})")
        area = rule.get('area')
        if not isinstance(area, str) or not area:
            report.error(f'{where}: area is required')
        elif area not in KNOWN_AREAS:
            report.warn(f'{where}: area {area!r} is not one of the documented areas; add it to ledger/README.md')
        design = rule.get('design')
        if design is None:
            rule['design'] = []
        elif not isinstance(design, list) or not all(isinstance(item, str) for item in design):
            report.error(f'{where}: design must be a list of "<spec>#<property>" strings')
            rule['design'] = []
        monitor = rule.get('monitor')
        if monitor is not None and not isinstance(monitor, str):
            report.error(f'{where}: monitor must be a check name, planned:<file> or null')
            rule['monitor'] = None
        if not isinstance(rule.get('escapes', []), list):
            report.error(f'{where}: escapes must be a list')
    return by_id


# ---------------------------------------------------------------------------
# Discovering tests
# ---------------------------------------------------------------------------

def _is_invariant_mark(func: ast.expr) -> bool:
    # pytest.mark.invariant / mark.invariant / _pytest.mark.invariant
    return (isinstance(func, ast.Attribute) and func.attr == 'invariant'
            and (isinstance(func.value, ast.Attribute) and func.value.attr == 'mark'
                 or isinstance(func.value, ast.Name) and func.value.id == 'mark'))


def _python_layers(tree: ast.Module) -> tuple[str, ...]:
    modules = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            modules.add(node.module)
            modules.update(f'{node.module}.{alias.name}' for alias in node.names)
    joined = ' '.join(sorted(modules))
    layers = []
    if 'hypothesis' in joined:
        layers.append('L4')
    if 'core.crashpoints' in joined or 'tests.support.faults' in joined or 'tests.support.fake_telegram' in joined:
        layers.append('L5')
    if 'sdk_transcripts' in joined:
        layers.append('L6')
    if 'invariant_monitors' in joined:
        layers.append('L9')
    return tuple(layers) or ('L3',)


def _enclosing_names(tree: ast.Module) -> dict[int, str]:
    """Map each line to the innermost class/function defined around it."""
    names: dict[int, str] = {}

    def visit(node: ast.AST, prefix: str) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                qualified = f'{prefix}{child.name}'
                start = min([child.lineno] + [d.lineno for d in child.decorator_list])
                for line in range(start, (child.end_lineno or child.lineno) + 1):
                    names[line] = qualified
                visit(child, qualified + '.')
            else:
                visit(child, prefix)

    visit(tree, '')
    return names


def discover_python_tags(root: Path, report: Report) -> list[Tag]:
    tags: list[Tag] = []
    for directory in PY_TEST_DIRS:
        base = root / directory
        if not base.is_dir():
            continue
        for path in sorted(base.rglob('test_*.py')):
            relative = path.relative_to(root).as_posix()
            try:
                tree = ast.parse(path.read_text(encoding='utf-8'), filename=relative)
            except (SyntaxError, UnicodeDecodeError) as exc:
                report.error(f'{relative}: cannot be parsed for invariant marks: {exc}')
                continue
            layers = _python_layers(tree)
            names = _enclosing_names(tree)
            for node in ast.walk(tree):
                if not (isinstance(node, ast.Call) and _is_invariant_mark(node.func)):
                    continue
                if not node.args:
                    report.error(f'{relative}:{node.lineno}: invariant mark without a rule id')
                for arg in node.args:
                    if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                        tags.append(Tag(arg.value, relative, node.lineno,
                                        names.get(node.lineno, '<module>'), layers))
                    else:
                        report.error(f'{relative}:{node.lineno}: invariant mark ids must be string literals')
    return tags


def discover_vitest_tags(root: Path) -> list[Tag]:
    tags: list[Tag] = []
    seen: set[Path] = set()
    for pattern in JS_TEST_GLOBS:
        for path in sorted(root.glob(pattern)):
            if path in seen or 'node_modules' in path.parts:
                continue
            seen.add(path)
            text = path.read_text(encoding='utf-8')
            relative = path.relative_to(root).as_posix()
            layers = ('L4',) if re.search(r'''from\s+['"]fast-check['"]''', text) else ('L3',)
            for match in JS_TEST_CALL.finditer(text):
                name = match.group(2)
                line = text.count('\n', 0, match.start()) + 1
                for rule_id in TAG_PATTERN.findall(name):
                    tags.append(Tag(rule_id, relative, line, name, layers))
    return tags


# ---------------------------------------------------------------------------
# Specs and monitors
# ---------------------------------------------------------------------------

def tla_definitions(spec: Path) -> set[str]:
    text = spec.read_text(encoding='utf-8')
    text = re.sub(r'\(\*.*?\*\)', '', text, flags=re.S)  # block comments
    text = re.sub(r'\\\*.*', '', text)  # line comments
    return set(re.findall(r'^\s*([A-Za-z_][A-Za-z0-9_]*)\s*(?:\([^)]*\))?\s*==', text, flags=re.M))


def cfg_checked_properties(spec: Path) -> set[str]:
    """Names listed under INVARIANT(S)/PROPERTY(IES) in the spec's passing model configs.

    A spec ``Foo.tla`` is checked by the ``Foo*.cfg`` files next to it (the same
    pairing as tools/run_tlc.py). Only configs that declare ``\\* EXPECT: pass``
    count: a config kept to reproduce a counterexample shows the property fails
    for that model, so it does not check the property holds.
    """
    checked: set[str] = set()
    for cfg in spec.parent.glob(f'{spec.stem}*.cfg'):
        raw = cfg.read_text(encoding='utf-8')
        if not re.search(r'^\\\*\s*EXPECT:\s*pass\s*$', raw, flags=re.M):
            continue
        text = re.sub(r'\\\*.*', '', raw)
        section = None
        for token in text.split():
            if token in ('INVARIANT', 'INVARIANTS', 'PROPERTY', 'PROPERTIES'):
                section = 'check'
            elif token.isupper() and token.isalpha():
                section = None
            elif section == 'check':
                checked.add(token)
    return checked


def check_planned_reference(root: Path, value: str, rule_id: str, what: str, where: str, report: Report) -> None:
    target = value[len(PLANNED_PREFIX):].strip()
    path = root / target
    if not target or not path.is_file():
        report.error(f'{where}: planned {what} points to missing file {target!r}')
    elif rule_id not in path.read_text(encoding='utf-8'):
        report.error(f'{where}: planned {what} file {target} does not mention {rule_id}')


def check_design(root: Path, rule: dict, report: Report, spec_cache: dict) -> list[str]:
    where = f"{rule['_file']}:{rule['id']}"
    properties = []
    for entry in rule['design']:
        if entry.startswith(PLANNED_PREFIX):
            check_planned_reference(root, entry, rule['id'], 'design', where, report)
            continue
        if '#' not in entry:
            report.error(f'{where}: design entry {entry!r} must look like <spec path>#<property>')
            continue
        spec_path, prop = entry.split('#', 1)
        spec = root / spec_path
        if not spec.is_file():
            report.error(f'{where}: design spec {spec_path} does not exist')
            continue
        if spec not in spec_cache:
            spec_cache[spec] = (tla_definitions(spec), cfg_checked_properties(spec))
        defined, checked = spec_cache[spec]
        if prop not in defined:
            report.error(f'{where}: property {prop} is not defined in {spec_path}')
            continue
        if prop not in checked:
            report.error(f'{where}: property {prop} is defined but no passing model ({spec.stem}*.cfg with'
                         f' EXPECT: pass) next to {spec_path} checks it')
        properties.append(entry)
    return properties


def monitor_registry(root: Path) -> set[str]:
    names: set[str] = set()
    for pattern in MONITOR_REGISTRY_GLOBS:
        for path in root.glob(pattern):
            names.update(MONITOR_DECORATOR.findall(path.read_text(encoding='utf-8')))
    return names


# ---------------------------------------------------------------------------
# Main check
# ---------------------------------------------------------------------------

def run(root: Path) -> tuple[Report, dict]:
    report = Report()
    ledger_dir = root / 'docs' / 'evaluation' / 'ledger'
    by_id = validate_entries(load_ledger(ledger_dir, report), report)
    tags = discover_python_tags(root, report) + discover_vitest_tags(root)
    monitors = monitor_registry(root)

    tags_by_rule: dict[str, list[Tag]] = defaultdict(list)
    for tag in tags:
        if not ID_PATTERN.match(tag.rule_id):
            report.error(f'{tag.file}:{tag.line}: malformed invariant tag {tag.rule_id!r}')
        elif tag.rule_id not in by_id:
            report.error(f'{tag.file}:{tag.line}: test {tag.test} is tagged {tag.rule_id}, which is not in the ledger')
        else:
            tags_by_rule[tag.rule_id].append(tag)
            if by_id[tag.rule_id].get('status') == 'retired':
                report.warn(f'{tag.file}:{tag.line}: test is tagged with retired rule {tag.rule_id}')

    spec_cache: dict = {}
    rows = []
    for rule_id, rule in sorted(by_id.items()):
        where = f"{rule['_file']}:{rule_id}"
        design = check_design(root, rule, report, spec_cache)
        monitor = rule.get('monitor')
        monitor_planned = isinstance(monitor, str) and monitor.startswith(PLANNED_PREFIX)
        if monitor_planned:
            check_planned_reference(root, monitor, rule_id, 'monitor', where, report)
        elif monitor and monitor not in monitors:
            report.warn(f'{where}: monitor {monitor!r} is not registered with @monitor(...) in any invariant_monitors.py')
        rule_tags = tags_by_rule.get(rule_id, [])
        if rule.get('status') == 'active' and rule.get('tier') == 'A':
            if not rule['design']:
                report.error(f'{where}: active tier A rule has no design property (or planned:<file>)')
            if not rule_tags:
                report.error(f'{where}: active tier A rule has no tagged test')
            if not monitor:
                report.error(f'{where}: active tier A rule has no monitor (or planned:<file>)')
        layers = sorted({layer for tag in rule_tags for layer in tag.layers} | ({'L2'} if design else set())
                        | ({'L9'} if monitor and not monitor_planned and monitor in monitors else set()))
        rows.append({
            'id': rule_id, 'file': rule['_file'], 'tier': rule.get('tier'), 'area': rule.get('area'),
            'status': rule.get('status'), 'design': design,
            'design_planned': any(item.startswith(PLANNED_PREFIX) for item in rule['design']),
            'tests': len(rule_tags), 'monitor': None if monitor_planned else monitor,
            'monitor_planned': monitor_planned, 'layers': layers,
            'escapes': len(rule.get('escapes') or []),
        })
    return report, summarize(rows, tags, report)


def summarize(rows: list[dict], tags: list[Tag], report: Report) -> dict:
    active = [row for row in rows if row['status'] == 'active']
    by_tier = {}
    for tier in sorted(TIERS):
        group = [row for row in active if row['tier'] == tier]
        coverage = {layer: (round(100 * sum(layer in row['layers'] for row in group) / len(group), 1)
                            if group else None) for layer in LAYERS}
        by_tier[tier] = {'rules': len(group), 'layer_coverage_percent': coverage}
    return {
        'rules': rows,
        'totals': {
            'rules': len(rows), 'active': len(active),
            'planned': sum(row['status'] == 'planned' for row in rows),
            'retired': sum(row['status'] == 'retired' for row in rows),
            'tagged_tests': len(tags), 'escapes': sum(row['escapes'] for row in rows),
        },
        'by_tier': by_tier,
        'errors': report.errors,
        'warnings': report.warnings,
    }


def render(summary: dict) -> str:
    lines = ['Invariant Ledger check', '']
    header = f"{'ID':<12} {'Tier':<4} {'Status':<8} {'Design':<8} {'Tests':>5}  {'Monitor':<36} Layers"
    lines += [header, '-' * len(header)]
    for row in summary['rules']:
        design = 'planned' if row['design_planned'] and not row['design'] else (str(len(row['design'])) if row['design'] else '-')
        monitor = 'planned' if row['monitor_planned'] else (row['monitor'] or '-')
        lines.append(f"{row['id']:<12} {row['tier'] or '?':<4} {row['status'] or '?':<8} {design:<8} "
                     f"{row['tests']:>5}  {monitor:<36} {','.join(row['layers']) or '-'}")
    totals = summary['totals']
    lines += ['', f"{totals['rules']} rules ({totals['active']} active, {totals['planned']} planned, "
                  f"{totals['retired']} retired); {totals['tagged_tests']} tagged tests", '']
    lines.append('Layer coverage of active rules (% of rules with at least one check in that layer):')
    lines.append('  Tier  Rules  ' + '  '.join(f'{layer:>5}' for layer in LAYERS))
    for tier, data in summary['by_tier'].items():
        cells = '  '.join(f"{'-' if value is None else format(value, '.0f') + '%':>5}"
                          for value in data['layer_coverage_percent'].values())
        lines.append(f"  {tier:<4}  {data['rules']:>5}  {cells}")
    for title, items in (('Warnings', summary['warnings']), ('Errors', summary['errors'])):
        if items:
            lines += ['', f'{title} ({len(items)}):'] + [f'  - {item}' for item in items]
    lines += ['', 'FAILED' if summary['errors'] else 'OK']
    return '\n'.join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--root', type=Path, default=Path(__file__).resolve().parent.parent,
                        help='repository root (default: the checkout containing this script)')
    parser.add_argument('--json', action='store_true', help='print the full report as JSON')
    parser.add_argument('--strict', action='store_true', help='treat warnings as violations')
    args = parser.parse_args(argv)
    report, summary = run(args.root.resolve())
    if args.strict and report.warnings:
        summary['errors'] = summary['errors'] + [f'(strict) {item}' for item in report.warnings]
    print(json.dumps(summary, indent=2) if args.json else render(summary))
    return 1 if summary['errors'] else 0


if __name__ == '__main__':
    sys.exit(main())
