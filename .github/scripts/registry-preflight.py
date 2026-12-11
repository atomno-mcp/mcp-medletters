"""Fail-closed, public readback for an immutable MCP Registry release."""

import copy
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import unittest
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import HTTPRedirectHandler, Request, build_opener

REGISTRY = 'https://registry.modelcontextprotocol.io'
OFFICIAL = 'io.modelcontextprotocol.registry/official'
NOT_FOUND = {'title': 'Not Found', 'status': 404, 'detail': 'Server not found'}
TAG = re.compile(r'v(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)')
SHA = re.compile(r'[0-9a-f]{40}')
REPO = re.compile(r'atomno-mcp/mcp-[a-z0-9]+(?:-[a-z0-9]+)*')
MAX_BODY = 1024 * 1024


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def unique_object(pairs):
    data = {}
    for key, value in pairs:
        require(key not in data, 'duplicate JSON member')
        data[key] = value
    return data


def invalid_number(_):
    raise ValueError('non-finite JSON number')


def read_json(raw):
    document = json.loads(raw.decode('utf-8'), object_pairs_hook=unique_object, parse_constant=invalid_number)
    require(isinstance(document, dict), 'expected JSON object')
    return document


def canonical(document):
    return json.dumps(document, sort_keys=True, ensure_ascii=False, separators=(',', ':'), allow_nan=False)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def request_json(url):
    request = Request(url, headers={'Accept': 'application/json, application/problem+json',
                                     'Cache-Control': 'no-cache', 'User-Agent': 'Atomno MCP Registry publisher'})
    try:
        response = build_opener(NoRedirect()).open(request, timeout=15)
    except HTTPError as error:
        response = error
    with response:
        require(response.geturl() == url and not response.headers.get('Location'), 'unexpected GET target or redirect')
        mime = response.headers.get_content_type()
        raw = response.read(MAX_BODY + 1)
        require(len(raw) <= MAX_BODY, 'GET response exceeded limit')
        return response.code, mime, raw


def checked_tag(value):
    require(isinstance(value, str) and TAG.fullmatch(value), 'expected an explicit vX.Y.Z tag')
    return value


def tagged_manifest(document, tag, repository):
    require(REPO.fullmatch(repository), 'unexpected GitHub repository')
    version = checked_tag(tag)[1:]
    repo = document.get('repository')
    packages = document.get('packages')
    require(document.get('name') == f'io.github.{repository}' and document.get('version') == version and
            isinstance(repo, dict) and repo.get('url') == f'https://github.com/{repository}',
            'tagged server identity, version or repository differs')
    require(isinstance(packages, list) and packages and all(
        isinstance(package, dict) and package.get('version') == version for package in packages),
        'every tagged package must match the release version')
    return document


def classify(expected, response):
    status, mime, raw = response
    require(status in (200, 404), f'unexpected Registry GET status {status}')
    if status == 404:
        require(mime == 'application/problem+json' and canonical(read_json(raw)) == canonical(NOT_FOUND),
                'Registry 404 is not the authoritative version-not-found response')
        return 'absent'
    require(mime == 'application/json', 'unexpected Registry 200 Content-Type')
    envelope = read_json(raw)
    require(set(envelope) == {'server', '_meta'} and isinstance(envelope['_meta'], dict) and
            set(envelope['_meta']) == {OFFICIAL} and isinstance(envelope['_meta'][OFFICIAL], dict) and
            envelope['_meta'][OFFICIAL].get('status') == 'active', 'unknown Registry envelope or inactive version')
    require(canonical(envelope['server']) == canonical(expected), 'existing Registry version differs from tagged server.json')
    return 'equal'


def registry_state(expected, get=request_json):
    name = quote(expected['name'], safe='')
    version = quote(expected['version'], safe='')
    path = f'/v0.1/servers/{name}/versions/{version}?include_deleted=true'
    return classify(expected, get(REGISTRY + path))


def decision(event, state):
    require(event in {'release', 'workflow_dispatch'}, 'unsupported event')
    if state == 'equal':
        return 'skip'
    require(state == 'absent' and event == 'release', 'dispatch is read-only and requires an existing exact version')
    return 'publish'


def event_tag(event, payload, ref, requested_tag, repository):
    if event == 'release':
        release = payload['release']
        tag = checked_tag(release['tag_name'])
        require(payload.get('action') == 'published' and release.get('draft') is False and ref == f'refs/tags/{tag}',
                'expected the actual published release event and exact tag ref')
        return tag
    require(event == 'workflow_dispatch' and ref == 'refs/heads/main', 'dispatch only verifies default main')
    tag = checked_tag(requested_tag)
    status, mime, raw = request_json(f'https://api.github.com/repos/{repository}/releases/tags/{tag}')
    require(status == 200 and mime == 'application/json', 'dispatch tag has no verified public GitHub Release')
    release = read_json(raw)
    require(release.get('tag_name') == tag and release.get('draft') is False and bool(release.get('published_at')),
            'dispatch requires the exact published release')
    return tag


def git(*args):
    outcome = subprocess.run(['git', *args], stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False, timeout=40)
    require(outcome.returncode == 0, f'tagged Git read failed ({args[0]})')
    return outcome.stdout


def output(name, value):
    with open(os.environ['GITHUB_OUTPUT'], 'a', encoding='utf-8') as file:
        file.write(f'{name}={value}\n')


def prepare():
    repository = os.environ['GITHUB_REPOSITORY']
    require(REPO.fullmatch(repository), 'unexpected GitHub repository')
    event = os.environ['GITHUB_EVENT_NAME']
    payload = read_json(Path(os.environ['GITHUB_EVENT_PATH']).read_bytes())
    tag = event_tag(event, payload, os.environ['GITHUB_REF'], os.environ.get('REQUESTED_TAG', ''), repository)
    git('fetch', '--depth=1', '--no-tags', f'https://github.com/{repository}', f'refs/tags/{tag}')
    commit = git('rev-parse', 'FETCH_HEAD^{commit}').decode().strip()
    require(SHA.fullmatch(commit) and (event != 'release' or commit == os.environ['GITHUB_SHA']),
            'published tag does not resolve to the release event commit')
    raw = git('show', commit + ':server.json')
    expected = tagged_manifest(read_json(raw), tag, repository)
    digest = hashlib.sha256(raw).hexdigest()
    pinned = os.environ.get('EXPECTED_MANIFEST_SHA')
    require(not pinned or digest == pinned, 'tagged server.json differs from verification job')
    state = registry_state(expected)
    plan = decision(event, state)
    if plan == 'publish':
        path = Path(os.environ['RUNNER_TEMP']) / 'atomno-mcp-registry' / 'server.json'
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(raw)
    output('decision', plan)
    output('manifest_sha', digest)
    print(f'Registry exact GET {"200, active and equal; no authentication or publishing" if state == "equal" else "404, version absent"}. Tag {tag}, commit {commit}.')


def saved_manifest():
    require(os.environ.get('GITHUB_EVENT_NAME') == 'release', 'Registry writes require a release event')
    path = Path(os.environ['RUNNER_TEMP']) / 'atomno-mcp-registry' / 'server.json'
    raw = path.read_bytes()
    require(hashlib.sha256(raw).hexdigest() == os.environ['EXPECTED_MANIFEST_SHA'], 'tagged manifest bytes changed after verification')
    return tagged_manifest(read_json(raw), os.environ['GITHUB_REF'].removeprefix('refs/tags/'), os.environ['GITHUB_REPOSITORY'])


def confirm(expected, get=request_json, sleep=time.sleep):
    for pause in (0, 2, 5):
        if pause:
            sleep(pause)
        if registry_state(expected, get) == 'equal':
            return
    raise ValueError('Registry write did not produce the exact active version')


class GuardTest(unittest.TestCase):
    def setUp(self):
        self.tag = 'v1.2.3'
        self.repo = 'atomno-mcp/mcp-fixture'
        self.server = {'$schema': 'schema', 'name': 'io.github.' + self.repo, 'version': '1.2.3',
                       'repository': {'url': 'https://github.com/' + self.repo}, 'title': 'fixture',
                       'packages': [{'version': '1.2.3'}, {'version': '1.2.3'}], '_meta': {'editor/fixture': {'item': True}}}
        self.envelope = {'server': copy.deepcopy(self.server), '_meta': {OFFICIAL: {'status': 'active', 'isLatest': True}}}

    @staticmethod
    def response(data, status=200, mime='application/json'):
        return status, mime, canonical(data).encode()

    def test_exact_uses_public_version_route_and_skips(self):
        def fake(url):
            self.assertEqual(url, REGISTRY + '/v0.1/servers/io.github.atomno-mcp%2Fmcp-fixture/versions/1.2.3?include_deleted=true')
            return self.response(self.envelope)

        self.assertEqual(decision('release', registry_state(self.server, fake)), 'skip')
        self.assertEqual(decision('workflow_dispatch', registry_state(self.server, fake)), 'skip')

    def test_only_authoritative_404_allows_releases_and_blocks_dispatch(self):
        state = classify(self.server, self.response(NOT_FOUND, 404, 'application/problem+json'))
        self.assertEqual(decision('release', state), 'publish')
        with self.assertRaises(ValueError):
            decision('workflow_dispatch', state)
        for reply in (self.response({'error': 'not found'}, 404), self.response(NOT_FOUND, 404),
                      self.response(NOT_FOUND | {'detail': 'route not found'}, 404, 'application/problem+json')):
            with self.assertRaises(ValueError):
                classify(self.server, reply)

    def test_fail_closed_errors(self):
        for code in (301, 302, 307, 401, 403, 429, 500, 503):
            with self.subTest(code=code), self.assertRaises(ValueError):
                classify(self.server, self.response(NOT_FOUND, code))
        for raw in (b'{', b'[]', b'{"server":0,"server":1}', b'{"server":NaN}'):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                classify(self.server, (200, 'application/json', raw))

        def timeout(_):
            raise TimeoutError('synthetic timeout')

        with self.assertRaises(TimeoutError):
            registry_state(self.server, timeout)

    def test_object_and_metadata_differences(self):
        for key in ('$schema', 'name', 'title', 'version', 'repository', 'packages', '_meta'):
            value = copy.deepcopy(self.envelope)
            value['server'].pop(key)
            with self.subTest(key=key), self.assertRaises(ValueError):
                classify(self.server, self.response(value))
        self.envelope['server']['_meta']['editor/fixture']['item'] = 1
        with self.assertRaises(ValueError):
            classify(self.server, self.response(self.envelope))
        self.envelope['server'] = self.server
        for status in ('deleted', 'deprecated', 'unknown'):
            self.envelope['_meta'][OFFICIAL]['status'] = status
            with self.subTest(status=status), self.assertRaises(ValueError):
                classify(self.server, self.response(self.envelope))
        self.envelope['_meta'][OFFICIAL]['status'] = 'active'
        self.envelope['_meta']['another/owner'] = {}
        with self.assertRaises(ValueError):
            classify(self.server, self.response(self.envelope))

    def test_release_ref_and_all_versions(self):
        payload = {'action': 'published', 'release': {'tag_name': self.tag, 'draft': False}}
        self.assertEqual(event_tag('release', payload, 'refs/tags/' + self.tag, '', self.repo), self.tag)
        with self.assertRaises(ValueError):
            event_tag('release', payload, 'refs/tags/v1.2.4', '', self.repo)
        with self.assertRaises(ValueError):
            checked_tag('latest')
        tagged_manifest(self.server, self.tag, self.repo)
        self.server['packages'][1]['version'] = '1.2.4'
        with self.assertRaises(ValueError):
            tagged_manifest(self.server, self.tag, self.repo)

    def test_race_requires_exact_equality(self):
        absent = self.response(NOT_FOUND, 404, 'application/problem+json')
        responses = iter((absent, self.response(self.envelope)))
        confirm(self.server, lambda _: next(responses), lambda _: None)
        with self.assertRaises(ValueError):
            confirm(self.server, lambda _: absent, lambda _: None)
        self.envelope['server']['title'] = 'other'
        with self.assertRaises(ValueError):
            confirm(self.server, lambda _: self.response(self.envelope), lambda _: None)


if __name__ == '__main__':
    action, = sys.argv[1:]
    try:
        if action == 'test':
            unittest.main(argv=[sys.argv[0]])
        elif action == 'prepare':
            prepare()
        elif action == 'before-auth':
            current = registry_state(saved_manifest())
            output('decision', decision('release', current))
            print(f'Registry before authentication: {current}.')
        elif action == 'confirm':
            confirm(saved_manifest())
            print('Registry public readback matches the complete active tagged server.json.')
        else:
            raise ValueError('unknown action')
    except (ValueError, KeyError, TypeError, OSError, URLError, subprocess.SubprocessError) as error:
        print(f'Registry guard rejected: {error}', file=sys.stderr)
        raise SystemExit(1) from None
