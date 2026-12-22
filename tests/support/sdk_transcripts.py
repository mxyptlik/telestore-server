"""Record what a released SDK sends to the server, and replay it against today's server.

Evaluation Philosophy layer L6 (compatibility, INV-CMP-001): a published client
version must keep working. Recording needs the old SDK's source once; replaying
needs nothing but the committed transcript, so every CI run checks that the
current server still answers each recorded request the way the old client
expects.

Recording runs an old ``telestore`` package (loaded from a directory under a
private module name) with its ``requests`` session routed into Django's test
client. Every exchange is saved: method, path, headers that matter, body (JSON,
or base64 for multipart and chunk bytes) and the response status plus the
*shape* of the JSON (key -> type), or the SHA-256 of a binary body. Values the
server generates (file ids, task ids, receipt ids) become variables: later
requests refer to ``{{v3}}`` and the variable is re-read from the same place in
the replayed response.

Replay sends the same requests to the current server and checks, step by step:
the status code is the same, every JSON key the old client saw is still there
with a compatible type (new keys are fine), and binary bodies are identical.
"""
from __future__ import annotations

import base64
import hashlib
import importlib.util
import io
import json
import re
import sys
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit

import requests
from requests.adapters import BaseAdapter
from requests.structures import CaseInsensitiveDict

TRANSCRIPTS = Path(__file__).resolve().parent / 'transcripts'
BASE_URL = 'http://sdk-transcripts.test'
KEPT_HEADERS = ('content-type', 'idempotency-key', 'upload-offset', 'range', 'if-range', 'x-api-key',
                'upload-length', 'tus-resumable')
ID_KEY = re.compile(r'(^|_)(id|ids|cursor)$')
UUIDISH = re.compile(r'^[0-9a-fA-F-]{8,}$|^[A-Za-z0-9_-]{16,}$')


def load_sdk(source: Path, alias: str):
    """Import an SDK package directory (containing client.py) as ``alias``."""
    init = source / '__init__.py'
    spec = importlib.util.spec_from_file_location(alias, init, submodule_search_locations=[str(source)])
    module = importlib.util.module_from_spec(spec)
    sys.modules[alias] = module
    spec.loader.exec_module(module)
    return module


def shape(value: Any) -> Any:
    """The type skeleton of a JSON value: what a client can rely on."""
    if isinstance(value, dict):
        return {key: shape(item) for key, item in sorted(value.items())}
    if isinstance(value, list):
        return [shape(value[0])] if value else []
    if value is None:
        return 'null'
    if isinstance(value, bool):
        return 'bool'
    if isinstance(value, (int, float)):
        return 'number'
    return 'string'


def compatible(old: Any, new: Any, path: str = '$') -> list[str]:
    """Problems an old client would hit reading ``new`` where it once read ``old``."""
    if old == 'null' or new == 'null':
        return []  # optional either way; clients built against 0.2.x tolerate null
    if isinstance(old, dict):
        if not isinstance(new, dict):
            return [f'{path}: was an object, now {new!r}']
        problems = []
        for key, item in old.items():
            if key not in new:
                problems.append(f'{path}.{key}: missing')
            else:
                problems.extend(compatible(item, new[key], f'{path}.{key}'))
        return problems
    if isinstance(old, list):
        if not isinstance(new, list):
            return [f'{path}: was a list, now {new!r}']
        return compatible(old[0], new[0], f'{path}[0]') if old and new else []
    return [] if old == new else [f'{path}: was {old}, now {new}']


def _walk(value: Any, path=()):
    if isinstance(value, dict):
        for key, item in value.items():
            yield from _walk(item, path + (key,))
    elif isinstance(value, list):
        for index, item in enumerate(value):
            yield from _walk(item, path + (index,))
    else:
        yield path, value


def _get(value: Any, path):
    for part in path:
        value = value[part]
    return value


class _Variables:
    def __init__(self):
        self.by_value: dict[str, str] = {}
        self.definitions: dict[str, dict] = {}

    def learn(self, step: int, body: Any):
        for path, value in _walk(body):
            key = str(path[-1]) if path else ''
            if isinstance(value, bool) or value is None:
                continue
            if isinstance(value, int) and ID_KEY.search(key) and value > 0:
                text = str(value)
            elif isinstance(value, str) and value and (ID_KEY.search(key) or (UUIDISH.match(value) and len(value) >= 16)):
                text = value
            else:
                continue
            if text not in self.by_value:
                name = f'v{len(self.by_value) + 1}'
                self.by_value[text] = name
                self.definitions[name] = {'step': step, 'path': list(path)}

    def _part(self, part: str) -> str:
        return '{{%s}}' % self.by_value[part] if part in self.by_value else part

    def template_path(self, path: str) -> str:
        route, _, query = path.partition('?')
        route = '/'.join(self._part(part) for part in route.split('/'))
        if not query:
            return route
        pairs = [pair.partition('=') for pair in query.split('&')]
        return route + '?' + '&'.join(f'{name}{eq}{self._part(value) if ID_KEY.search(name) else value}'
                                      for name, eq, value in pairs)

    def template_json(self, body: Any) -> Any:
        if isinstance(body, dict):
            return {key: self.template_json(item) for key, item in body.items()}
        if isinstance(body, list):
            return [self.template_json(item) for item in body]
        if isinstance(body, (str, int)) and not isinstance(body, bool) and str(body) in self.by_value:
            return {'$var': self.by_value[str(body)], '$type': type(body).__name__}
        return body


class DjangoAdapter(BaseAdapter):
    """A requests transport that sends to django.test.Client and records the exchange."""

    def __init__(self, client, case, api_key: str, on_exchange: Callable[[dict], None]):
        super().__init__()
        self.client, self.case, self.api_key, self.on_exchange = client, case, api_key, on_exchange

    def send(self, request, stream=False, timeout=None, verify=True, cert=None, proxies=None):
        parts = urlsplit(request.url)
        path = parts.path + (f'?{parts.query}' if parts.query else '')
        body = request.body or b''
        if hasattr(body, 'read'):
            body = body.read()
        if isinstance(body, str):
            body = body.encode()
        headers = {name.lower(): value for name, value in request.headers.items() if name.lower() in KEPT_HEADERS}
        response = send_to_django(self.client, self.case, request.method, path, body, headers)
        self.on_exchange({'method': request.method, 'path': path, 'headers': headers, 'body': body,
                          'status': response.status_code, 'response': response})
        return _to_requests(request, response)

    def close(self):
        pass


def send_to_django(client, case, method, path, body: bytes, headers: dict):
    extra = {f"HTTP_{name.upper().replace('-', '_')}": value for name, value in headers.items()
             if name != 'content-type'}
    content_type = headers.get('content-type', 'application/octet-stream')
    with case.captureOnCommitCallbacks(execute=True):
        return client.generic(method, path, data=body, content_type=content_type, **extra)


def _to_requests(request, django_response):
    response = requests.Response()
    response.status_code = django_response.status_code
    response.headers = CaseInsensitiveDict({key: value for key, value in django_response.items()})
    content = b''.join(django_response.streaming_content) if django_response.streaming else django_response.content
    response.raw = io.BytesIO(content)
    response._content = content
    response.url = request.url
    response.request = request
    response.encoding = 'utf-8'
    return response


def _response_record(django_response, content: bytes) -> dict:
    content_type = django_response.get('Content-Type', '')
    if 'json' in content_type:
        return {'kind': 'json', 'shape': shape(json.loads(content or b'null'))}
    return {'kind': 'bytes', 'sha256': hashlib.sha256(content).hexdigest(), 'length': len(content)}


class Recorder:
    def __init__(self, sdk_version: str, api_key: str):
        self.sdk_version, self.api_key = sdk_version, api_key
        self.flows: dict[str, list[dict]] = {}
        self._steps: list[dict] = []
        self._variables = _Variables()

    def flow(self, name: str):
        self._steps = self.flows.setdefault(name, [])
        self._variables = _Variables()
        return self

    def exchange(self, item: dict):
        response = item['response']
        content = b''.join(response.streaming_content) if response.streaming else response.content
        if response.streaming:  # the adapter reads it again
            response.streaming_content = iter([content])
        headers = {key: ('{{api_key}}' if key == 'x-api-key' else value) for key, value in item['headers'].items()}
        body: dict
        if headers.get('content-type', '').startswith('application/json'):
            body = {'json': self._variables.template_json(json.loads(item['body'] or b'null'))}
        else:
            body = {'base64': base64.b64encode(item['body']).decode()}
        step = len(self._steps)
        record = {'method': item['method'], 'path': self._variables.template_path(item['path']),
                  'headers': headers, 'body': body, 'status': item['status'],
                  'response': _response_record(response, content)}
        self._steps.append(record)
        if record['response']['kind'] == 'json':
            self._variables.learn(step, json.loads(content or b'null'))
        record['defines'] = {name: spec['path'] for name, spec in self._variables.definitions.items()
                             if spec['step'] == step}

    def save(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        data = {'sdk_version': self.sdk_version, 'recorded_with': 'tests/support/sdk_transcripts.py',
                'flows': self.flows}
        path.write_text(json.dumps(data, indent=1, sort_keys=True) + '\n', encoding='utf-8')


def _fill(value: Any, variables: dict) -> Any:
    if isinstance(value, dict) and set(value) == {'$var', '$type'}:
        raw = variables[value['$var']]
        return int(raw) if value['$type'] == 'int' else str(raw)
    if isinstance(value, dict):
        return {key: _fill(item, variables) for key, item in value.items()}
    if isinstance(value, list):
        return [_fill(item, variables) for item in value]
    return value


def replay_flow(steps: list[dict], client, case, api_key: str) -> list[str]:
    """Replay one recorded flow; return every incompatibility found (empty when compatible)."""
    variables: dict[str, Any] = {}
    problems = []
    for index, step in enumerate(steps):
        path = re.sub(r'\{\{(v\d+)\}\}', lambda m: str(variables[m.group(1)]), step['path'])
        headers = {key: (api_key if value == '{{api_key}}' else value) for key, value in step['headers'].items()}
        if 'json' in step['body']:
            body = json.dumps(_fill(step['body']['json'], variables)).encode()
        else:
            body = base64.b64decode(step['body']['base64'])
        response = send_to_django(client, case, step['method'], path, body, headers)
        content = b''.join(response.streaming_content) if response.streaming else response.content
        where = f"step {index} {step['method']} {step['path']}"
        if response.status_code != step['status']:
            problems.append(f'{where}: status {response.status_code}, the old client saw {step["status"]}')
            break
        expected = step['response']
        if expected['kind'] == 'json':
            data = json.loads(content or b'null')
            problems.extend(f'{where}: {problem}' for problem in compatible(expected['shape'], shape(data)))
            for name, json_path in step.get('defines', {}).items():
                variables[name] = _get(data, json_path)
        elif hashlib.sha256(content).hexdigest() != expected['sha256']:
            problems.append(f'{where}: body differs ({len(content)} bytes, was {expected["length"]})')
    return problems
