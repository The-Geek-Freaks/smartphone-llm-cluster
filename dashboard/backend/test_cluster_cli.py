import io
import json
import os
import tempfile
import unittest
import unittest.mock
import urllib.error
from pathlib import Path

import cluster_cli as cli

SNAPSHOT = {'models': [{'id': 'Big-7B.gguf', 'name': 'Big 7B', 'hosts': ['P1', 'P2'], 'kind': None, 'state': 'active', 'tokPerSec': 3.1},
                       {'id': 'Small.gguf', 'name': 'Small 135M', 'hosts': ['P3', 'P4'], 'kind': 'copies', 'state': 'active', 'tokPerSec': 110}],
            'llm': {'library': [{'id': 'Other.gguf', 'name': 'Other', 'meta': '5 GB', 'state': 'available', 'fit': 'passt'}]}, 'nodes': [{'id': 'P1', 'label': 'Phone One'}]}


class Recorder:
    def __init__(self, answers=None):
        self.calls = []
        self.answers = answers or {}

    def __call__(self, method, path, body, timeout, kind):
        self.calls.append((method, path, body, kind))
        status, data = self.answers.get((method, path.split('?')[0]), (200, {'ok': True}))
        return status, data if isinstance(data, bytes) else json.dumps(data).encode(), 'http://test'


def run(argv, answers=None, env=None):
    recorder = Recorder(answers)
    out, err = io.StringIO(), io.StringIO()
    with unittest.mock.patch.dict(os.environ, dict({'PHONE_CLUSTER_ACTOR': 'codex'}, **(env or {})), clear=False):
        code = cli.main(argv, call=recorder, out=out, err=err)
    return code, out.getvalue(), err.getvalue(), recorder.calls


class Commands(unittest.TestCase):
    def test_each_command_becomes_the_right_request(self):
        cases = [(['phones', '--live'], ('GET', '/api/agent/devices?live=1', None)),
                 (['phone', 'LGV30'], ('GET', '/api/agent/devices/LGV30', None)),
                 (['apps', 'LGV30'], ('GET', '/api/agent/devices/LGV30/apps', None)),
                 (['install', 'LGV30', 'apk/Tool.apk'], ('POST', '/api/agent/devices/LGV30/apps', {'path': 'apk/Tool.apk'})),
                 (['install', 'LGV30', '0123456789abcdef-x.apk'], ('POST', '/api/agent/devices/LGV30/apps', {'file': '0123456789abcdef-x.apk'})),
                 (['services'], ('GET', '/api/agent/services', None)),
                 (['service', 'web'], ('GET', '/api/agent/services/web', None)),
                 (['restart', 'web'], ('POST', '/api/agent/services/web/restart', {})),
                 (['scale', 'web', '3'], ('POST', '/api/agent/services/web/scale', {'replicas': 3})),
                 (['move', 'web', 'A', 'B'], ('POST', '/api/agent/services/web/move', {'from': 'A', 'to': 'B'})),
                 (['remove', 'web', '--force'], ('DELETE', '/api/agent/services/web?force=1', None)),
                 (['logs', 'web', 'A', '--lines', '5'], ('GET', '/api/agent/services/web/logs?lines=5&phone=A', None)),
                 (['catalog-install', 'whoami', '--replicas', '2'], ('POST', '/api/agent/catalog/whoami/install', {'target': 'auto', 'replicas': 2})),
                 (['catalog-remove', 'whoami'], ('POST', '/api/agent/catalog/whoami/remove', {})),
                 (['journal', '--limit', '7'], ('GET', '/api/agent/journal?limit=7', None)),
                 (['reconcile'], ('POST', '/api/agent/reconcile', {})),
                 (['action', 'rule.toggle', '{"id": "battery", "on": false}'], ('POST', '/api/ui/action', {'type': 'rule.toggle', 'payload': {'id': 'battery', 'on': False}})),
                 (['api', 'get', '/api/pool/state'], ('GET', '/api/pool/state', None)),
                 (['api', 'POST', '/api/pool/start', '{"model_id": "x.gguf"}'], ('POST', '/api/pool/start', {'model_id': 'x.gguf'}))]
        for argv, (method, path, body) in cases:
            code, out, err, calls = run(argv)
            self.assertEqual(code, 0, argv)
            got = calls[-1]
            self.assertEqual((got[0], got[1], json.loads(got[2]) if got[2] else None), (method, path, body), argv)

    def test_shell_prints_the_output_and_returns_the_phones_exit_code(self):
        answers = {('POST', '/api/agent/devices/A/shell'): (200, {'exit': 3, 'output': 'line\n', 'truncated': False})}
        code, out, err, calls = run(['shell', 'A', 'ls', '-la', '/sdcard'], answers)
        self.assertEqual((code, out), (3, 'line\n'))
        self.assertEqual(json.loads(calls[0][2]), {'cmd': 'ls -la /sdcard', 'timeout': 120})
        code, out, err, calls = run(['--timeout', '5000', 'linux', 'A', 'apk add x'])
        self.assertEqual(json.loads(calls[0][2])['timeout'], 900)

    def test_refusal_is_shown_and_fails(self):
        answers = {('POST', '/api/agent/devices/A/shell'): (409, {'error': 'refused', 'reason': 'would_restart_or_cut_remote_access'})}
        code, out, err, calls = run(['shell', 'A', 'reboot'], answers)
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(out)['reason'], 'would_restart_or_cut_remote_access')

    def test_files_go_up_and_down(self):
        with tempfile.TemporaryDirectory() as folder:
            local = Path(folder) / 'tool.sh'
            local.write_bytes(b'echo hi\n')
            code, out, err, calls = run(['upload', str(local)])
            self.assertEqual(calls[0], ('PUT', '/api/agent/files/tool.sh', b'echo hi\n', 'application/octet-stream'))
            code, out, err, calls = run(['push', 'A', str(local), '/sdcard/my file.sh'])
            self.assertEqual(calls[0][:3], ('PUT', '/api/agent/devices/A/file?path=%2Fsdcard%2Fmy%20file.sh', b'echo hi\n'))
            target = Path(folder) / 'back.bin'
            code, out, err, calls = run(['pull', 'A', '/sdcard/x', str(target)], {('GET', '/api/agent/devices/A/file'): (200, b'\x00\x01raw')})
            self.assertEqual((code, target.read_bytes(), json.loads(out)['bytes']), (0, b'\x00\x01raw', 5))
            spec = Path(folder) / 'service.json'
            spec.write_text('{"id": "job", "kind": "process", "command": ["x"]}')
            code, out, err, calls = run(['create', str(spec)])
            self.assertEqual((calls[0][1], json.loads(calls[0][2])['id']), ('/api/agent/services', 'job'))

    def test_chat_asks_the_first_phone_of_the_chosen_model(self):
        answers = {('GET', '/api/ui/snapshot'): (200, SNAPSHOT), ('POST', '/api/chat'): (200, {'device_id': 'P1', 'model': 'Big-7B.gguf', 'content': 'Acht.\n'})}
        code, out, err, calls = run(['chat', 'Wie', 'viele', 'Beine?'], answers)
        self.assertEqual((code, out), (0, 'Acht.\n'))
        self.assertEqual(json.loads(calls[1][2]), {'device_id': 'P1', 'messages': [{'role': 'user', 'content': 'Wie viele Beine?'}], 'max_tokens': 128})
        code, out, err, calls = run(['chat', '--model', 'small', '--max-tokens', '32', 'hi'], answers)
        self.assertEqual((json.loads(calls[1][2])['device_id'], json.loads(calls[1][2])['max_tokens']), ('P3', 32))
        code, out, err, calls = run(['chat', '--phone', 'P9', 'hi'], answers)
        self.assertEqual((len(calls), json.loads(calls[0][2])['device_id']), (1, 'P9'))
        code, out, err, calls = run(['chat', '--model', 'nothing', 'hi'], answers)
        self.assertEqual((code, len(calls)), (1, 1))
        self.assertIn('no such model', err)

    def test_models_and_status_are_summaries(self):
        code, out, err, calls = run(['models'], {('GET', '/api/ui/snapshot'): (200, SNAPSHOT)})
        view = json.loads(out)
        self.assertEqual([m['id'] for m in view['loaded']], ['Big-7B.gguf', 'Small.gguf'])
        self.assertEqual(view['library'][0]['fit'], 'passt')
        code, out, err, calls = run(['status'], {('GET', '/api/agent'): (200, {'you': 'codex', 'served_by': 'agent-api', 'dashboard_up': False, 'phones': ['A'], 'reconcile': {}, 'routes': [1, 2]})})
        self.assertEqual(json.loads(out), {'answered_by': 'http://test', 'you': 'codex', 'served_by': 'agent-api', 'dashboard_up': False, 'phones': ['A'], 'reconcile': {}})

    def test_output_streams_are_switched_to_utf8(self):
        class Stream(io.StringIO):
            def reconfigure(self, **settings):
                self.settings = settings
        out, err = Stream(), Stream()
        with unittest.mock.patch.dict(os.environ, {'PHONE_CLUSTER_ACTOR': 'codex'}):
            cli.main(['tasks'], call=Recorder({('GET', '/api/agent/tasks'): (200, {'tasks': [{'title': 'web umziehen', 'target': 'A \u2192 B'}]})}), out=out, err=err)
        self.assertEqual((out.settings, err.settings), ({'encoding': 'utf-8', 'errors': 'replace'},) * 2)
        self.assertIn('A \u2192 B', out.getvalue())

    def test_missing_arguments_name_and_unknown_command(self):
        for argv in (['shell', 'A'], ['move', 'web', 'A'], ['nonsense']):
            with self.assertRaises(SystemExit, msg=argv):
                run(argv)
        with unittest.mock.patch.dict(os.environ, {'PHONE_CLUSTER_ACTOR': '', 'HOME': tempfile.gettempdir(), 'USERPROFILE': tempfile.gettempdir()}):
            err = io.StringIO()
            self.assertEqual(cli.main(['status'], call=Recorder(), out=io.StringIO(), err=err), 3)
            self.assertIn('no name', err.getvalue())


class Failover(unittest.TestCase):
    def test_next_address_is_tried_when_one_does_not_answer(self):
        seen = []

        class Answer(io.BytesIO):
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *args):
                self.close()

        def opener(request, timeout):
            seen.append((request.full_url, request.get_header('X-cluster-actor'), request.get_header('Content-type')))
            if ':47833' in request.full_url:
                raise urllib.error.URLError('connection refused')
            return Answer(b'{"ok": true}')
        status, raw, where = cli.http_call('POST', '/api/agent/reconcile', b'{}', 'jarvis', opener=opener, addresses=['http://a:47833', 'http://a:47832', 'http://b:47832'], probe=lambda base: True)
        self.assertEqual((status, json.loads(raw), where), (200, {'ok': True}, 'http://a:47832'))
        self.assertEqual(seen, [('http://a:47833/api/agent/reconcile', 'jarvis', 'application/json'), ('http://a:47832/api/agent/reconcile', 'jarvis', 'application/json')])

    def test_an_address_that_takes_no_connection_is_skipped_without_sending_anything(self):
        seen = []

        class Answer(io.BytesIO):
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *args):
                self.close()

        def opener(request, timeout):
            seen.append(request.full_url)
            return Answer(b'{}')
        status, raw, where = cli.http_call('GET', '/api/agent', None, 'jarvis', opener=opener, addresses=['http://filtered:47833', 'http://open:47832'], probe=lambda base: 'open' in base)
        self.assertEqual((where, seen), ('http://open:47832', ['http://open:47832/api/agent']))

        def refuse(address, timeout):
            raise OSError('timed out')
        self.assertFalse(cli.reachable('http://x:47833', connect=refuse))
        asked = []
        self.assertTrue(cli.reachable('http://x:47833', connect=lambda address, timeout: asked.append((address, timeout)) or io.BytesIO()))
        self.assertEqual(asked, [(('x', 47833), cli.CONNECT_SECONDS)])

    def test_an_answer_with_an_error_status_is_an_answer(self):
        def opener(request, timeout):
            raise urllib.error.HTTPError(request.full_url, 409, 'Conflict', {}, io.BytesIO(b'{"error": "offline"}'))
        status, raw, where = cli.http_call('GET', '/api/agent/devices/A', None, 'jarvis', opener=opener, addresses=['http://a:1', 'http://a:2'], probe=lambda base: True)
        self.assertEqual((status, json.loads(raw), where), (409, {'error': 'offline'}, 'http://a:1'))

    def test_nothing_answers(self):
        def opener(request, timeout):
            raise OSError('no route to host')
        with self.assertRaises(cli.Unreachable) as caught:
            cli.http_call('GET', '/api/agent', None, 'jarvis', opener=opener, addresses=['http://a:1', 'http://a:2'], probe=lambda base: True)
        self.assertIn('http://a:1', str(caught.exception))
        self.assertIn('http://a:2', str(caught.exception))
        out, err = io.StringIO(), io.StringIO()

        def down(*args):
            raise cli.Unreachable('all four')
        with unittest.mock.patch.dict(os.environ, {'PHONE_CLUSTER_ACTOR': 'codex'}):
            self.assertEqual(cli.main(['status'], call=down, out=out, err=err), 2)
        self.assertIn('no address answered', err.getvalue())

    def test_addresses_come_from_the_environment_or_the_defaults(self):
        with unittest.mock.patch.dict(os.environ, {'PHONE_CLUSTER_URLS': ' http://x:1/ , http://y:2 '}):
            self.assertEqual(cli.urls(), ['http://x:1', 'http://y:2'])
        with tempfile.TemporaryDirectory() as home, unittest.mock.patch.dict(os.environ, {'PHONE_CLUSTER_URLS': '', 'HOME': home, 'USERPROFILE': home}):
            self.assertEqual(cli.urls(), list(cli.DEFAULT_URLS))
            (Path(home) / '.config/phone-cluster').mkdir(parents=True)
            (Path(home) / '.config/phone-cluster/urls').write_text('# tailnet only\nhttp://t:47833\nhttp://t:47832/\n')
            self.assertEqual(cli.urls(), ['http://t:47833', 'http://t:47832'])
            (Path(home) / '.config/phone-cluster/actor').write_text('helper\n')
            with unittest.mock.patch.dict(os.environ, {'PHONE_CLUSTER_ACTOR': ''}):
                self.assertEqual(cli.actor_name(), 'helper')
                self.assertEqual(cli.actor_name('codex'), 'codex')


if __name__ == '__main__':
    unittest.main()
