import io
import json
import tempfile
import types
import unittest
from pathlib import Path

import agent_api as api
import phone_exec
import workloads as wl
from test_workloads import FakePhones, lock, LOCKS


class Phones(FakePhones):
    """The stand-in phones plus what only the interface asks for."""

    def __init__(self):
        super().__init__()
        self.files = {('A', '/sdcard/note.txt'): b'hello'}
        self.screens = []

    def agent_shell(self, phone, command, timeout=30):
        reason = phone_exec.refusal(command, self.never_wake(phone))
        if reason:
            raise phone_exec.ExecError('refused', reason)
        self._need(phone)
        return {'exit': 0, 'output': 'ran ' + command + '\n', 'truncated': False}

    def logcat(self, phone, lines=200):
        if not 1 <= lines <= 2000:
            raise phone_exec.ExecError('refused', 'lines_out_of_range')
        return {'exit': 0, 'output': 'log\n' * min(lines, 3), 'truncated': False}

    def screen(self, phone, on):
        if on and self.never_wake(phone):
            raise phone_exec.ExecError('refused', 'screen_must_stay_off')
        self.screens.append((phone, on))

    def packages(self, phone, everything=False):
        self._need(phone)
        return sorted(self.installed.get(phone, set())) + (['android'] if everything else [])

    def install(self, phone, apk, timeout=900):
        super().install(phone, apk, timeout)
        return 'Success'

    def pull(self, phone, remote, local, timeout=900):
        self._need(phone)
        Path(local).write_bytes(self.files[(phone, remote)])

    def sh(self, phone, command, timeout=30, limit=None):
        if command.startswith('wc -c < '):
            self._need(phone)
            data = self.files.get((phone, command[8:].strip("'")))
            return {'exit': 0 if data is not None else 1, 'output': str(len(data)) + '\n' if data is not None else 'No such file', 'truncated': False}
        return super().sh(phone, command, timeout, limit)

    def push(self, phone, local, remote, timeout=900):
        super().push(phone, local, remote, timeout)
        if remote.startswith('/sdcard/'):
            self.files[(phone, remote)] = Path(local).read_bytes()


class Bench(unittest.TestCase):
    def setUp(self):
        LOCKS.clear()
        self.dir = tempfile.TemporaryDirectory()
        self.root = Path(self.dir.name)
        for arch in ('aarch64', 'arm'):
            (self.root / 'workloads/runtime' / arch).mkdir(parents=True)
            (self.root / 'workloads/runtime' / arch / 'proot').write_bytes(b'x')
        (self.root / 'workloads/runtime/VERSION').write_text('rt-1\n')
        (self.root / 'apk').mkdir()
        (self.root / 'apk/Tool.apk').write_bytes(b'apk')
        self.phones = Phones()
        self.services = wl.Workloads(self.root, self.phones, lock, fetch_image=self.fetch, clock=lambda: 1000)
        self.journal = []
        self.ran = []
        self.api = api.Api(self.phones, self.services, lambda *a: self.journal.append(a), protected=lambda p: p.startswith('com.cluster.'),
                           here='test', journal_path=self.root / 'journal.jsonl', cluster_up=lambda: True, runner=self.runner)

    def tearDown(self):
        self.dir.cleanup()

    def fetch(self, image, arch, cache, refresh=False):
        tar = self.root / 'image.tar'
        tar.write_bytes(b'tar')
        return {'tar': tar, 'digest': 'sha256:x', 'config': {'entrypoint': [], 'cmd': ['run'], 'env': {}, 'workdir': '/', 'ports': [], 'user': ''}}

    def runner(self, argv, **kw):
        self.ran.append(argv)
        return types.SimpleNamespace(returncode=0, stdout=b'', stderr=b'')

    def call(self, method, path, body=None, actor='codex', raw=None, headers=None):
        headers = dict({api.HEADER: actor} if actor else {}, **(headers or {}))
        data = raw if raw is not None else (json.dumps(body).encode() if body is not None else b'')
        return self.api.handle(method, path, headers, len(data), io.BytesIO(data))


class Callers(Bench):
    def test_known_agents_get_in_and_everyone_else_is_told_how(self):
        for name in ('jarvis', 'codex', 'pricebot', 'helper', 'claude-desktop', 'Codex', ' jarvis '):
            self.assertEqual(self.call('GET', '/api/agent', actor=name)[0], 200, name)
        for name in (None, '', 'stranger', 'root; rm', 'x' * 40):
            status, body = self.call('GET', '/api/agent', actor=name)
            self.assertEqual((status, body['error']), (401, 'actor_required'), name)
            self.assertIn('X-Cluster-Actor', body['hint'])
            self.assertIn('helper', body['known'])

    def test_a_web_page_is_turned_away_even_with_a_name(self):
        status, body = self.call('GET', '/api/agent', headers={'Origin': 'http://evil.example'})
        self.assertEqual(status, 401)

    def test_actor_list_can_come_from_the_operator_and_a_broken_list_falls_back(self):
        self.api._actors = lambda: {'newbot'}
        self.assertEqual(self.call('GET', '/api/agent', actor='newbot')[0], 200)
        self.assertEqual(self.call('GET', '/api/agent', actor='codex')[0], 401)

        def broken():
            raise OSError('unreadable')
        self.api._actors = broken
        self.assertEqual(self.call('GET', '/api/agent', actor='codex')[0], 200)

    def test_index_describes_itself(self):
        status, body = self.call('GET', '/api/agent/')
        self.assertEqual((status, body['you'], body['served_by'], body['dashboard_up']), (200, 'codex', 'test', True))
        self.assertEqual(body['phones'], ['A', 'B', 'C'])
        paths = [r['path'] for r in body['routes']]
        self.assertIn('/api/agent/services', paths)
        self.assertTrue(any(r['path'] == '/api/chat' for r in body['dashboard_routes']))
        self.assertEqual(self.call('POST', '/api/agent', {})[0], 405)
        self.assertEqual(self.call('GET', '/api/other')[0], 404)
        self.assertEqual(self.call('GET', '/api/agent/nothing')[0], 404)

    def test_every_change_is_written_down_with_the_caller_and_reads_are_not(self):
        self.call('GET', '/api/agent/devices')
        self.assertEqual(self.journal, [])
        self.call('POST', '/api/agent/devices/A/shell', {'cmd': 'id'}, actor='helper')
        self.call('POST', '/api/agent/devices/A/shell', {'cmd': 'reboot'}, actor='jarvis')
        self.call('POST', '/api/agent/reconcile', {}, actor='codex')
        self.assertEqual(self.journal, [('helper', 'A', 'agent:POST devices/A/shell', '200'), ('jarvis', 'A', 'agent:POST devices/A/shell', '409'),
                                        ('codex', '-', 'agent:POST reconcile', '202')])

    def test_a_failing_journal_does_not_fail_the_action(self):
        def full(*args):
            raise OSError('disk full')
        self.api.journal = full
        self.assertEqual(self.call('POST', '/api/agent/devices/A/shell', {'cmd': 'id'})[0], 200)


class PhonesRoutes(Bench):
    def test_list_and_detail(self):
        status, body = self.call('GET', '/api/agent/devices')
        self.assertEqual(status, 200)
        self.assertEqual([(d['id'], d['state']) for d in body['devices']], [('A', 'online'), ('B', 'online'), ('C', 'online')])
        self.assertNotIn('memory_available_bytes', body['devices'][0])
        self.phones.up.discard('B')
        live = self.call('GET', '/api/agent/devices?live=1')[1]['devices']
        self.assertEqual(live[0]['memory_available_bytes'], 4 << 30)
        self.assertEqual(live[1]['state'], 'offline')
        self.assertNotIn('memory_available_bytes', live[1])
        self.assertEqual(self.call('GET', '/api/agent/devices/A')[1]['memory_available_bytes'], 4 << 30)
        self.assertEqual(self.call('GET', '/api/agent/devices/Z')[0], 404)
        status, body = self.call('GET', '/api/agent/devices/B')
        self.assertEqual((status, body), (409, {'error': 'offline'}))

    def test_shell_runs_and_the_two_rules_answer_with_their_reason(self):
        self.assertEqual(self.call('POST', '/api/agent/devices/A/shell', {'cmd': 'getprop ro.product.model'})[1]['output'], 'ran getprop ro.product.model\n')
        self.assertEqual(self.call('POST', '/api/agent/devices/A/shell', {'cmd': 'svc power reboot'}),
                         (409, {'error': 'refused', 'reason': 'would_restart_or_cut_remote_access'}))
        self.phones.never.add('A')
        self.assertEqual(self.call('POST', '/api/agent/devices/A/shell', {'cmd': 'input keyevent KEYCODE_WAKEUP'})[1]['reason'], 'screen_must_stay_off')
        self.assertEqual(self.call('POST', '/api/agent/devices/A/screen', {'on': True})[1]['reason'], 'screen_must_stay_off')
        self.assertEqual(self.call('POST', '/api/agent/devices/A/screen', {'on': False}), (200, {'screen': 'off'}))
        for bad in ({}, {'cmd': 'x', 'extra': 1}, ['cmd']):
            self.assertEqual(self.call('POST', '/api/agent/devices/A/shell', bad)[0], 400, bad)
        self.assertEqual(self.call('POST', '/api/agent/devices/A/shell', raw=b'{not json')[0], 400)
        self.assertEqual(self.call('POST', '/api/agent/devices/A/shell', raw=b'x' * (api.MAX_JSON + 1))[0], 400)
        self.assertEqual(self.call('POST', '/api/agent/devices/A/screen', {'on': 'yes'})[0], 400)

    def test_linux_toolbox(self):
        status, body = self.call('POST', '/api/agent/devices/A/linux', {'cmd': 'apk add jq'})
        self.assertEqual((status, body['exit']), (200, 0))
        status, body = self.call('POST', '/api/agent/devices/C/linux', {'cmd': 'true'})
        self.assertEqual((status, body['environment']), (200, 'busybox'))
        self.assertTrue(self.call('GET', '/api/agent/devices/A')[1]['toolbox'])
        self.assertEqual((self.call('GET', '/api/agent/devices/A')[1]['linux'], self.call('GET', '/api/agent/devices/C')[1]['linux']), ('alpine', 'busybox'))

    def test_apps_install_start_stop_uninstall_and_protection(self):
        self.assertEqual(self.call('POST', '/api/agent/devices/A/apps', {'path': 'apk/Tool.apk'}), (200, {'installed': 'Success'}))
        self.assertEqual(self.call('GET', '/api/agent/devices/A/apps')[1], {'packages': ['pkg.from.apk']})
        self.assertIn('android', self.call('GET', '/api/agent/devices/A/apps?all=1')[1]['packages'])
        for bad in ({'path': '../etc/passwd'}, {'path': 'apk/Tool.apk', 'file': 'x'}, {}, {'path': 'apk/Missing.apk'}):
            self.assertIn(self.call('POST', '/api/agent/devices/A/apps', bad)[0], (400, 404), bad)
        self.assertEqual(self.call('POST', '/api/agent/devices/A/apps/pkg.from.apk/start', {'component': 'pkg.from.apk/.Svc', 'service': True})[0], 200)
        self.assertEqual(self.call('POST', '/api/agent/devices/A/apps/pkg.from.apk/stop', {})[0], 200)
        self.assertEqual(self.call('POST', '/api/agent/devices/A/apps/com.cluster.app/stop', {}), (409, {'error': 'protected_package', 'hint': 'this app keeps the phone in the cluster; repeat with force to do it anyway'}))
        self.assertEqual(self.call('POST', '/api/agent/devices/A/apps/com.cluster.app/stop', {'force': True})[0], 200)
        self.assertEqual(self.call('DELETE', '/api/agent/devices/A/apps/com.cluster.app')[0], 409)
        self.assertEqual(self.call('DELETE', '/api/agent/devices/A/apps/com.cluster.app?force=1')[0], 200)
        self.assertEqual(self.call('DELETE', '/api/agent/devices/A/apps/pkg.from.apk')[0], 200)
        self.assertEqual(self.call('DELETE', '/api/agent/devices/A/apps/not_a_package')[0], 400)

    def test_files_on_the_phone(self):
        status, body = self.call('GET', '/api/agent/devices/A/file?path=/sdcard/note.txt')
        self.assertEqual((status, body.data, body.name), (200, b'hello', 'note.txt'))
        self.assertEqual(self.call('GET', '/api/agent/devices/A/file?path=/sdcard/none.txt'), (404, {'error': 'no_such_file'}))
        self.assertEqual(self.call('PUT', '/api/agent/devices/A/file?path=/sdcard/new.bin', raw=b'12345'), (201, {'path': '/sdcard/new.bin', 'bytes': 5}))
        self.assertEqual(self.phones.files[('A', '/sdcard/new.bin')], b'12345')
        for bad in ('relative', '/a/../b', "/x'; rm -rf /", '/x$(id)', ''):
            self.assertEqual(self.call('GET', '/api/agent/devices/A/file?path=' + bad.replace(' ', '%20').replace(';', '%3B'))[0], 400, bad)
        self.assertEqual(self.call('PUT', '/api/agent/devices/A/file?path=/sdcard/empty', raw=b'')[0], 400)
        self.phones.files[('A', '/sdcard/huge')] = b'x'
        original = self.phones.sh
        self.phones.sh = lambda phone, command, timeout=30, limit=None: {'exit': 0, 'output': str(api.MAX_DOWNLOAD + 1), 'truncated': False} if command.startswith('wc -c') else original(phone, command, timeout, limit)
        self.assertEqual(self.call('GET', '/api/agent/devices/A/file?path=/sdcard/huge')[0], 413)

    def test_logcat_and_probe(self):
        self.assertEqual(self.call('GET', '/api/agent/devices/A/logcat?lines=2')[1]['output'], 'log\nlog\n')
        self.assertEqual(self.call('GET', '/api/agent/devices/A/logcat?lines=many')[0], 400)
        self.assertEqual(self.call('GET', '/api/agent/devices/A/logcat?lines=9999')[1]['reason'], 'lines_out_of_range')
        status, body = self.call('POST', '/api/agent/devices/A/probe', {})
        self.assertEqual((status, body['proot'], body['arch']), (200, True, 'aarch64'))


class ServiceRoutes(Bench):
    def test_whole_life_of_a_service_through_the_interface(self):
        status, body = self.call('POST', '/api/agent/services', {'id': 'job', 'kind': 'process', 'command': ['x'], 'replicas': 2}, actor='jarvis')
        self.assertEqual((status, body['createdBy'], body['desired']), (201, 'jarvis', 'running'))
        self.services.reconcile()
        self.services.reconcile()
        status, body = self.call('GET', '/api/agent/services')
        self.assertEqual((status, body['services'][0]['running']), (200, 2))
        self.assertTrue(body['reconcile']['result'].startswith('ok'))
        self.assertEqual(self.call('GET', '/api/agent/services/job')[1]['id'], 'job')
        self.assertEqual(self.call('GET', '/api/agent/services/job/logs?lines=5')[1]['output'], 'line one\nline two\n')
        for action, body in (('stop', {}), ('start', {}), ('restart', {}), ('scale', {'replicas': 1}), ('autostart', {'on': False})):
            self.assertIn(self.call('POST', '/api/agent/services/job/' + action, body)[0], (200, 202), action)
        self.assertEqual(self.call('POST', '/api/agent/services/job/update', {}), (409, {'error': 'nothing_to_update'}))
        self.assertEqual(self.call('POST', '/api/agent/services/job/scale', {'replicas': 99}), (400, {'error': 'invalid_replicas'}))
        self.assertEqual(self.call('POST', '/api/agent/services/job/move', {'from': 'Z', 'to': 'A'}), (400, {'error': 'invalid_move'}))
        self.assertEqual(self.call('POST', '/api/agent/services/job/dance', {})[0], 404)
        self.assertEqual(self.call('POST', '/api/agent/services/job/stop', {'x': 1})[0], 400)
        self.assertEqual(self.call('GET', '/api/agent/services/nope'), (404, {'error': 'unknown_service'}))
        self.assertEqual(self.call('POST', '/api/agent/services', {'id': 'job', 'kind': 'process', 'command': ['x']}), (409, {'error': 'service_exists'}))
        self.assertEqual(self.call('POST', '/api/agent/services', {'id': 'Bad', 'kind': 'process', 'command': ['x']}), (400, {'error': 'invalid_id'}))
        self.assertEqual(self.call('POST', '/api/agent/services', {'id': 'j2', 'kind': 'process', 'command': ['x'], 'what': 1}), (400, {'error': 'unknown_field_what'}))
        self.assertEqual(self.call('DELETE', '/api/agent/services/job?force=1'), (200, {'removed': 'job'}))
        self.assertTrue(any(t['title'].startswith('job') for t in self.call('GET', '/api/agent/tasks')[1]['tasks']))

    def test_uploads(self):
        status, body = self.call('PUT', '/api/agent/files/tool.sh', raw=b'echo hi\n')
        self.assertEqual((status, body['bytes']), (201, 8))
        self.assertEqual(self.call('GET', '/api/agent/files')[1]['files'][0]['id'], body['id'])
        self.assertEqual(self.call('POST', '/api/agent/devices/A/apps', {'file': body['id']})[0], 200)
        self.assertEqual(self.call('DELETE', '/api/agent/files/' + body['id'])[0], 200)
        self.assertEqual(self.call('DELETE', '/api/agent/files/' + body['id']), (404, {'error': 'unknown_file'}))
        self.assertEqual(self.call('PUT', '/api/agent/files/bad%20name', raw=b'x'), (400, {'error': 'invalid_file_name'}))

    def test_catalogue(self):
        self.assertEqual(self.call('GET', '/api/agent/catalog'), (200, {'catalog': []}))
        entry = {'id': 'echo', 'name': 'Echo', 'category': 'Test', 'desc': 'antwortet', 'spec': {'kind': 'process', 'command': ['busybox', 'nc', '-lk', '-p', '9000']}}
        self.assertEqual(self.call('POST', '/api/agent/catalog', entry), (201, {'added': 'echo'}))
        self.assertEqual(self.call('POST', '/api/agent/catalog/echo/install', {'target': 'B'})[0], 202)
        self.assertEqual(self.call('POST', '/api/agent/catalog/echo/install', {'replicas': 0})[0], 400)
        self.assertEqual(self.call('POST', '/api/agent/catalog/nope/install', {}), (404, {'error': 'unknown_catalog_entry'}))
        self.assertEqual(self.call('POST', '/api/agent/catalog/echo/remove', {})[0], 202)

    def test_journal_is_read_from_the_end(self):
        lines = [json.dumps({'actor': 'codex', 'n': i}) for i in range(30)] + ['broken line']
        (self.root / 'journal.jsonl').write_text('\n'.join(lines) + '\n')
        entries = self.call('GET', '/api/agent/journal?limit=5')[1]['entries']
        self.assertEqual([e['n'] for e in entries], [26, 27, 28, 29])
        self.assertEqual(self.call('GET', '/api/agent/journal?limit=0')[0], 400)
        self.api.journal_path = None
        self.assertEqual(self.call('GET', '/api/agent/journal')[1], {'entries': []})

    def test_restarting_one_of_the_two_programs(self):
        self.assertEqual(self.call('POST', '/api/agent/control/dashboard/restart', {}), (202, {'restarting': 'phone-dashboard.service'}))
        self.assertEqual(self.ran[-1], ['systemctl', '--user', '--no-block', 'restart', 'phone-dashboard.service'])
        self.assertEqual(self.call('POST', '/api/agent/control/sshd/restart', {})[0], 404)
        self.api.runner = lambda argv, **kw: types.SimpleNamespace(returncode=1, stdout=b'', stderr=b'Unit not found')
        self.assertEqual(self.call('POST', '/api/agent/control/agent-api/restart', {}), (502, {'error': 'restart_failed', 'reason': 'Unit not found'}))


if __name__ == '__main__':
    unittest.main()
