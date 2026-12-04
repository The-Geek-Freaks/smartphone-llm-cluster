import contextlib
import json
import re
import subprocess
import tempfile
import types
import unittest
import urllib.error
from pathlib import Path

import replica_pool as rp

MODEL = {'id': 'm.gguf', 'sha256': 'a' * 64, 'size_bytes': 4 * 1024 ** 3}
NEED = 5 * 1024 ** 3
TUNING = {'supported': True, 'max_threads': 8, 'default_cpu_threads': 4, 'default_batch_threads': 8, 'default_poll': 100}


class Phone:
    def __init__(self, available_kb=20 * 1024 * 1024, models=('m.gguf',), sha='a' * 64):
        self.available_kb = available_kb
        self.models = list(models)
        self.sha = sha
        self.can = True
        self.running = False
        self.replica = False
        self.thermal = 0
        self.tuning = dict(TUNING)
        self.start_hangs = False
        self.stop_ignored = False
        self.reachable = True
        self.calls = []

    def status(self):
        return {'canCoord': self.can, 'coordinator': self.running, 'apiReady': self.running, 'replica': self.replica, 'models': list(self.models), 'coordinator_cpu_tuning': self.tuning}

    def post(self, path, body):
        self.calls.append((path, body))
        if path == '/coord/start' and not self.start_hangs:
            self.running = True
        elif path == '/coord/stop' and not self.stop_ignored:
            self.running = False


class Response:
    def __init__(self, status=200, body=b'{}'):
        self.status = status
        self.body = body

    def read(self, limit=-1):
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class Registry:
    def __init__(self, root, names):
        self.root = root
        self.mapping = {name: '192.168.1.%d:5555' % (10 + i) for i, name in enumerate(names)}
        self.leases = {}
        self.released = []

    def read(self):
        return dict(self.mapping)

    def device_identity(self, name):
        return {'serial': 'serial-' + name, 'model': 'hw-' + name}

    def device_lock(self, *args, **kwargs):
        return contextlib.nullcontext()

    def lease(self, serial):
        return self.leases.get(serial)

    def claim(self, serial, actor, ttl, uncertain_reason=None):
        if serial in self.leases:
            raise ValueError('Device is already reserved')
        self.leases[serial] = {'actor': actor, 'token': 'token-' + serial, 'uncertain': True, 'reason': uncertain_reason}
        return self.leases[serial]

    def release(self, serial, actor, token):
        lease = self.leases[serial]
        if lease['actor'] != actor or lease['token'] != token:
            raise ValueError('mismatch')
        self.released.append(serial)
        del self.leases[serial]


class Ticker:
    def __init__(self):
        self.now = 0.0

    def clock(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class PoolCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.phones = {'a': Phone(), 'b': Phone(), 'c': Phone()}
        self.reg = Registry(Path(self.tmp.name), list(self.phones))
        self.by_host = {self.reg.mapping[name].rsplit(':', 1)[0]: phone for name, phone in self.phones.items()}
        self.ticker = Ticker()
        self.runtime = types.SimpleNamespace(REG=self.reg, private_ip=lambda ip: ip.is_private, Adb=lambda **k: None,
                                             physical_identity=lambda adb, transport: self.reg.device_identity(next(n for n, t in self.reg.mapping.items() if t == transport)),
                                             read_device_ports=lambda transport: {'rpc': 50052, 'status': 50053, 'api': 8080, 'bench': 50059},
                                             getjson=self.getjson, phone_open=self.phone_open, adb_run=self.adb_run,
                                             thermal=lambda text: int(m.group(1)) if (m := re.search(r'Thermal Status: (\d)', text)) else None)
        self.core = types.SimpleNamespace(node_budget_bytes=lambda available, coordinator: int(available * 0.6) - 600 * 1024 * 1024)
        self.path = Path(self.tmp.name) / 'pool.json'
        self.pool = self.make()

    def make(self):
        return rp.ReplicaPool(self.runtime, self.core, self.path, sleep=self.ticker.sleep, clock=self.ticker.clock)

    def phone(self, url):
        match = re.fullmatch(r'http://([0-9.]+):(\d+)(/.*)', url)
        phone = self.by_host[match.group(1)]
        if not phone.reachable:
            raise urllib.error.URLError('unreachable')
        return phone, int(match.group(2)), match.group(3)

    def getjson(self, url):
        phone, port, path = self.phone(url)
        if port == 50053 and path == '/status':
            return phone.status()
        if port == 8080 and path == '/props' and phone.running:
            return {'model_alias': rp.MODEL_DIR + 'm.gguf', 'total_slots': 1, 'default_generation_settings': {'n_ctx': 2048}, 'is_sleeping': False}
        raise urllib.error.URLError('refused')

    def phone_open(self, request, timeout=None, deadline=None):
        url = request if isinstance(request, str) else request.full_url
        phone, port, path = self.phone(url)
        if port == 8080 and path == '/health':
            if phone.running:
                return Response(200)
            raise urllib.error.URLError('refused')
        if port == 50053 and not isinstance(request, str):
            phone.post(path, json.loads(request.data))
            return Response(202)
        raise urllib.error.URLError('refused')

    def adb_run(self, transport, *args, timeout=3):
        phone = self.by_host[transport.rsplit(':', 1)[0]]
        if args[:2] == ('dumpsys', 'thermalservice'):
            return 'Thermal Status: %d\n' % phone.thermal if phone.thermal is not None else 'nothing\n'
        if args[:2] == ('cat', '/proc/meminfo'):
            return 'MemTotal: 99 kB\nMemAvailable:   %d kB\n' % phone.available_kb
        if 'sha256sum' in args:
            if phone.sha is None:
                raise subprocess.CalledProcessError(1, 'adb', stderr=('sha256sum: ' + args[-1] + ': Permission denied').encode())
            return phone.sha + '  ' + args[-1] + '\n'
        raise AssertionError(args)

    def devices(self, names):
        return [{'id': n, 'need_bytes': NEED} for n in names]

    def start(self, names=('a', 'b')):
        return self.pool.start(MODEL, 2048, self.devices(names))


class StartTests(PoolCase):
    def test_copies_start_on_every_phone_with_tuned_threads_and_pinned_leases(self):
        result = self.start()
        self.assertEqual(result, {'state': 'active', 'started': ['a', 'b'], 'failed': {}})
        self.assertEqual({k: (v['uncertain'], v['reason']) for k, v in self.reg.leases.items()}, {'serial-a': (True, rp.LEASE_REASON), 'serial-b': (True, rp.LEASE_REASON)})
        # a single-phone instance, not the app's replica mode, with batch threads on the fast cores
        self.assertEqual(self.phones['a'].calls, [('/coord/start', {'model': 'm.gguf', 'source': '', 'ngl': 0, 'ctx': 2048, 'cpu_threads': 4, 'batch_threads': 4, 'poll': 100})])
        self.assertEqual(self.pool.ready(), [{'id': 'a', 'host': '192.168.1.10', 'port': 8080, 'slots': 1}, {'id': 'b', 'host': '192.168.1.11', 'port': 8080, 'slots': 1}])
        public = self.pool.public()
        self.assertEqual((public['state'], public['model_id'], public['context_tokens'], public['members'][0]['tuning']), ('active', 'm.gguf', 2048, {'cpu_threads': 4, 'batch_threads': 4, 'poll': 100}))
        self.assertNotIn('token-serial', json.dumps(public))
        self.assertNotIn('lease_hash', json.dumps(public))
        self.assertNotIn('serial', json.dumps(public))

    def test_phone_that_takes_no_thread_settings_starts_with_its_defaults(self):
        self.phones['a'].tuning = {'supported': False}
        self.assertEqual(self.start(['a'])['started'], ['a'])
        self.assertEqual(self.phones['a'].calls, [('/coord/start', {'model': 'm.gguf', 'source': '', 'ngl': 0, 'ctx': 2048})])

    def test_phone_with_a_foreign_lease_is_left_alone(self):
        self.reg.leases['serial-b'] = {'actor': 'phone-preservation', 'token': 'x'}
        result = self.start()
        self.assertEqual((result['state'], result['started'], result['failed']), ('active', ['a'], {'b': 'device_busy'}))
        self.assertEqual(self.phones['b'].calls, [])
        self.assertEqual(self.reg.leases['serial-b']['actor'], 'phone-preservation')

    def test_preflight_refusals_release_the_phone_before_anything_is_started(self):
        cases = {'model_missing': lambda p: setattr(p, 'models', []), 'insufficient_per_node_memory': lambda p: setattr(p, 'available_kb', 4 * 1024 * 1024),
                 'thermal_hold': lambda p: setattr(p, 'thermal', 3), 'thermal_unknown': lambda p: setattr(p, 'thermal', None),
                 'model_hash_mismatch': lambda p: setattr(p, 'sha', 'b' * 64), 'coordinator_running': lambda p: setattr(p, 'running', True),
                 'unowned_replica_running': lambda p: setattr(p, 'replica', True), 'cannot_hold_whole_model': lambda p: setattr(p, 'can', False)}
        for reason, change in cases.items():
            with self.subTest(reason=reason):
                self.setUp()
                change(self.phones['b'])
                result = self.start()
                self.assertEqual(result['failed'], {'b': reason})
                self.assertEqual(result['started'], ['a'])
                self.assertNotIn('serial-b', self.reg.leases)
                self.assertEqual(self.phones['b'].calls, [])

    def test_unreadable_model_uses_the_http_check_when_one_is_given(self):
        self.phones['a'].sha = None
        seen = []
        self.pool.verify_http = lambda host, ports, model: seen.append((host, model['id']))
        self.assertEqual(self.start(['a'])['started'], ['a'])
        self.assertEqual(seen, [('192.168.1.10', 'm.gguf')])

    def test_unreadable_model_without_http_check_is_refused(self):
        self.phones['a'].sha = None
        self.assertEqual(self.start(['a'])['failed'], {'a': 'model_unreadable'})

    def test_start_that_never_confirms_is_stopped_after_the_load_budget(self):
        self.phones['a'].start_hangs = True
        result = self.start(['a'])
        self.assertEqual(result, {'state': 'stopped', 'started': [], 'failed': {'a': 'start_unconfirmed'}})
        self.assertEqual(self.phones['a'].calls[-1][0], '/coord/stop')
        self.assertEqual(self.reg.leases, {})
        self.assertEqual(self.pool.data['error'], 'no_copy_started')

    def test_unclear_start_keeps_the_lease_pinned(self):
        phone = self.phones['a']
        original = phone.post

        def start_then_vanish(path, body):
            original(path, body)
            if path == '/coord/start':
                phone.reachable = False
        phone.post = start_then_vanish
        result = self.start(['a'])
        self.assertEqual((result['state'], result['started'], result['failed']), ('uncertain', [], {'a': 'start_unconfirmed'}))
        self.assertIn('serial-a', self.reg.leases)
        self.assertEqual(self.pool.public()['members'][0]['state'], 'uncertain')

    def test_nothing_started_returns_to_stopped(self):
        for phone in self.phones.values():
            phone.models = []
        result = self.start()
        self.assertEqual(result['state'], 'stopped')
        self.assertEqual((self.pool.data['actor'], self.pool.data['members'], self.reg.leases), (None, {}, {}))

    def test_second_start_is_refused_while_a_pool_exists(self):
        self.start(['a'])
        with self.assertRaises(rp.PoolError) as caught:
            self.start(['b'])
        self.assertEqual(str(caught.exception), 'pool_busy')

    def test_invalid_requests(self):
        for model, ctx, devices in ((dict(MODEL, id='../x.gguf'), 2048, [{'id': 'a', 'need_bytes': 1}]), (dict(MODEL, sha256='zz'), 2048, [{'id': 'a', 'need_bytes': 1}]),
                                    (MODEL, 64, [{'id': 'a', 'need_bytes': 1}]), (MODEL, 2048, []), (MODEL, 2048, [{'id': 'a', 'need_bytes': 1}, {'id': 'a', 'need_bytes': 1}]),
                                    (MODEL, 2048, [{'id': 'a', 'need_bytes': 0}])):
            with self.assertRaises(rp.PoolError):
                self.pool.start(model, ctx, devices)
        self.assertEqual(self.pool.data['state'], 'stopped')

    def test_unknown_device_is_reported_not_raised(self):
        result = self.start(['a', 'zz'])
        self.assertEqual(result['failed'], {'zz': 'unregistered_device'})

    def test_a_copy_can_be_added_to_a_running_pool(self):
        self.start(['a'])
        result = self.pool.add(self.devices(['b']))
        self.assertEqual(result, {'state': 'active', 'started': ['b'], 'failed': {}})
        self.assertEqual([m['id'] for m in self.pool.ready()], ['a', 'b'])
        self.assertEqual(self.pool.add(self.devices(['c']))['started'], ['c'])
        for bad in (['a'], [], ['c', 'c']):
            with self.assertRaises(rp.PoolError):
                self.pool.add(self.devices(bad))

    def test_adding_needs_a_running_pool_and_a_failed_addition_leaves_it_running(self):
        with self.assertRaises(rp.PoolError) as caught:
            self.pool.add(self.devices(['a']))
        self.assertEqual(str(caught.exception), 'pool_not_active')
        self.start(['a'])
        self.phones['b'].thermal = 3
        result = self.pool.add(self.devices(['b']))
        self.assertEqual((result['state'], result['failed']), ('active', {'b': 'thermal_hold'}))
        self.assertEqual(set(self.reg.leases), {'serial-a'})


class StopTests(PoolCase):
    def test_stop_gives_every_phone_back(self):
        self.start()
        result = self.pool.stop()
        self.assertEqual(result, {'state': 'stopped', 'stopped': ['a', 'b'], 'failed': {}})
        self.assertEqual(self.reg.leases, {})
        self.assertFalse(self.phones['a'].running)
        self.assertEqual(self.phones['a'].calls[-1], ('/coord/stop', {}))
        self.assertEqual(json.loads(self.path.read_text())['members'], {})

    def test_unconfirmed_stop_pins_the_lease_and_recover_releases_it_later(self):
        self.start(['a'])
        self.phones['a'].stop_ignored = True
        result = self.pool.stop()
        self.assertEqual((result['state'], result['failed']), ('uncertain', {'a': 'stop_unconfirmed'}))
        self.assertIn('serial-a', self.reg.leases)
        self.phones['a'].running = False
        self.assertEqual(self.pool.recover(), {'state': 'stopped'})
        self.assertEqual(self.reg.leases, {})

    def test_single_copy_can_be_stopped(self):
        self.start()
        result = self.pool.stop(only=['b'])
        self.assertEqual((result['state'], result['stopped']), ('active', ['b']))
        self.assertEqual([m['id'] for m in self.pool.ready()], ['a'])

    def test_foreign_lease_is_never_stopped(self):
        self.start(['a'])
        self.reg.leases['serial-a']['actor'] = 'someone-else'
        result = self.pool.stop()
        self.assertEqual(result['failed'], {'a': 'claim_mismatch'})
        self.assertNotIn('/coord/stop', [c[0] for c in self.phones['a'].calls])

    def test_changed_transport_is_not_touched(self):
        self.start(['a'])
        self.reg.mapping['a'] = '192.168.1.99:5555'
        result = self.pool.stop()
        self.assertEqual(result['failed'], {'a': 'transport_changed'})
        self.assertIn('serial-a', self.reg.leases)


class OwnershipTests(PoolCase):
    def test_owns_only_its_own_pin(self):
        self.start(['a'])
        lease = self.reg.leases['serial-a']
        self.assertTrue(self.pool.owns('a', 'serial-a', lease))
        self.assertFalse(self.pool.owns('a', 'serial-a', dict(lease, token='other')))
        self.assertFalse(self.pool.owns('a', 'serial-a', dict(lease, actor='dashboard-replicas-000')))
        self.assertFalse(self.pool.owns('a', 'serial-x', lease))
        self.assertFalse(self.pool.owns('b', 'serial-b', lease))
        self.assertFalse(self.pool.owns('a', 'serial-a', None))

    def test_restart_of_the_service_adopts_running_copies(self):
        self.start()
        self.phones['b'].running = False
        again = self.make()
        self.assertEqual(again.data['state'], 'active')
        self.assertEqual(again.recover(), {'state': 'active'})
        self.assertEqual([m['id'] for m in again.ready()], ['a'])
        self.assertEqual(set(self.reg.leases), {'serial-a'})

    def test_recover_adopts_a_claim_whose_digest_was_not_recorded(self):
        self.start(['a'])
        self.pool.data['members']['a']['lease_hash'] = None
        self.pool._save()
        again = self.make()
        self.assertEqual(again.recover(), {'state': 'active'})
        self.assertTrue(again.owns('a', 'serial-a', self.reg.leases['serial-a']))

    def test_recover_drops_a_member_without_a_lease_and_flags_a_foreign_one(self):
        self.start()
        del self.reg.leases['serial-a']
        self.reg.leases['serial-b']['actor'] = 'someone-else'
        self.assertEqual(self.pool.recover(), {'state': 'uncertain'})
        self.assertEqual([(m['id'], m['state'], m['error']) for m in self.pool.public()['members']], [('b', 'uncertain', 'claim_mismatch')])

    def test_recover_keeps_an_unreachable_phone_pinned(self):
        self.start(['a'])
        self.phones['a'].reachable = False
        self.assertEqual(self.pool.recover(), {'state': 'uncertain'})
        self.assertIn('serial-a', self.reg.leases)

    def test_watch_reports_health_and_releases_a_copy_whose_process_is_gone(self):
        self.start(['a', 'b', 'c'])
        self.assertEqual(self.pool.watch(), {'a': True, 'b': True, 'c': True})
        self.phones['a'].reachable = False
        self.phones['b'].running = False
        self.assertEqual(self.pool.watch(), {'a': False, 'b': None, 'c': True})
        self.assertEqual(set(self.reg.leases), {'serial-a', 'serial-c'})
        self.assertEqual(self.pool.data['state'], 'active')

    def test_state_files(self):
        self.path.write_text('{"version":1,"state":"stopped","members":{}}')
        self.assertEqual(self.make().data['version'], 2)
        for bad in ('{"version":3,"members":{}}', '{"version":1,"state":"active","members":{"a":{}}}', '[]'):
            self.path.write_text(bad)
            with self.assertRaises(rp.PoolError):
                self.make()


PIXEL_CORES = '0 188\n1 188\n2 188\n3 188\n4 731\n5 731\n6 731\n7 1024\n'
APP_DIR = '/data/app/~~guvCue7jIoS-Syqu6Vk7sw==/com.distai.app-jlRfueZuWsaLZof_n67Fmg=='


class ShellRunnerTests(PoolCase):
    """Phone 'a' gets its copy from the adb shell, 'b' through the app."""

    def setUp(self):
        super().setUp()
        self.pgrep_patterns = []
        self.binaries = {}
        for phone in self.phones.values():
            phone.shell_running = False
            phone.shell_cmds = []
            phone.variant = 'v86'
            phone.cores = PIXEL_CORES
            phone.binary_present = True
            plain = phone.status
            phone.status = lambda plain=plain, phone=phone: dict(plain(), variant=phone.variant)

    def make(self):
        return rp.ReplicaPool(self.runtime, self.core, self.path, sleep=self.ticker.sleep, clock=self.ticker.clock, shell_devices=lambda: {'a'},
                              shell_binary=lambda name, model_id: self.binaries.get((name, model_id)))

    def getjson(self, url):
        phone, port, path = self.phone(url)
        if port == 8080 and path == '/props' and phone.shell_running:
            return {'model_alias': rp.MODEL_DIR + 'm.gguf', 'total_slots': 1, 'default_generation_settings': {'n_ctx': 2048}, 'is_sleeping': False}
        return super().getjson(url)

    def phone_open(self, request, timeout=None, deadline=None):
        url = request if isinstance(request, str) else request.full_url
        phone, port, path = self.phone(url)
        if port == 8080 and path == '/health' and phone.shell_running:
            return Response(200)
        return super().phone_open(request, timeout=timeout, deadline=deadline)

    def adb_run(self, transport, *args, timeout=3):
        phone = self.by_host[transport.rsplit(':', 1)[0]]
        first = args[0]
        if first.startswith('pgrep -f '):
            self.pgrep_patterns.append(first)
            return '4711\n' if phone.shell_running else ''
        if args == ('pm', 'path', 'com.distai.app'):
            return 'package:' + APP_DIR + '/base.apk\n'
        if first.startswith("ls '"):
            return 'present\n' if phone.binary_present else ''
        if first == rp.SHELL_CORES:
            return phone.cores
        if first.startswith('export HOME='):
            phone.shell_cmds.append(first)
            if not phone.start_hangs:
                phone.shell_running = True
            return ''
        if first.startswith('pkill -f '):
            phone.shell_cmds.append(first)
            if not phone.stop_ignored:
                phone.shell_running = False
            return ''
        return super().adb_run(transport, *args, timeout=timeout)

    def test_shell_copy_starts_with_the_apps_binary_on_the_strong_cores(self):
        result = self.start()
        self.assertEqual(result, {'state': 'active', 'started': ['a', 'b'], 'failed': {}})
        a, b = self.phones['a'], self.phones['b']
        self.assertEqual(a.calls, [])                       # the app was not asked to start anything
        self.assertEqual(len(a.shell_cmds), 1)
        cmd = a.shell_cmds[0]
        self.assertIn("nohup '" + APP_DIR + "/lib/arm64/libllamaserver_v86.so' -m '" + rp.MODEL_DIR + "m.gguf' -c 2048 -np 1 -t 4 -tb 4 --cpu-strict 1 -C f0 --host 0.0.0.0 --port 8080 --metrics", cmd)
        self.assertIn('< /dev/null &', cmd)
        self.assertEqual(b.calls[0][0], '/coord/start')     # the other phone goes through the app as before
        self.assertEqual(b.shell_cmds, [])
        members = {m['id']: m for m in self.pool.public()['members']}
        self.assertEqual((members['a']['runner'], members['a']['tuning']), ('shell', {'cpu_threads': 4, 'batch_threads': 4, 'mask': 'f0', 'runner': 'shell'}))
        self.assertEqual(members['b']['runner'], 'app')
        self.assertEqual([r['id'] for r in self.pool.ready()], ['a', 'b'])

    def test_stop_kills_the_shell_server_and_gives_the_phone_back(self):
        self.start(['a'])
        result = self.pool.stop()
        self.assertEqual(result, {'state': 'stopped', 'stopped': ['a'], 'failed': {}})
        a = self.phones['a']
        self.assertFalse(a.shell_running)
        self.assertEqual(a.shell_cmds[-1], "pkill -f '[l]ibllamaserver_v86\\.so .*--port 8080( |$)' || true")
        self.assertTrue(all("'[l]ibllamaserver_v86\\.so .*--port 8080( |$)'" in p for p in self.pgrep_patterns), self.pgrep_patterns)
        self.assertEqual(a.calls, [])
        self.assertEqual(self.reg.leases, {})

    def test_another_server_binary_can_be_named_per_phone_and_model(self):
        # Inkling needs llama.cpp master, which the app's build is not: the operator puts that server on the phone.
        self.binaries[('a', 'm.gguf')] = '/data/local/tmp/llama-server-master'
        self.assertEqual(self.start(['a'])['started'], ['a'])
        a = self.phones['a']
        self.assertIn("nohup '/data/local/tmp/llama-server-master' -m '" + rp.MODEL_DIR + "m.gguf' -c 2048 -np 1 -t 4 -tb 4 --cpu-strict 1 -C f0 --host 0.0.0.0 --port 8080", a.shell_cmds[0])
        self.assertTrue(all("'[l]lama-server-master .*--port 8080( |$)'" in p for p in self.pgrep_patterns), self.pgrep_patterns)
        self.pool.stop()
        self.assertEqual(a.shell_cmds[-1], "pkill -f '[l]lama-server-master .*--port 8080( |$)' || true")

    def test_a_binary_outside_the_allowed_folder_is_refused(self):
        for bad in ('/system/bin/sh', '/data/local/tmp/../x', "/data/local/tmp/a'; reboot; '", '/data/local/tmp/', 7):
            self.setUp()
            self.binaries[('a', 'm.gguf')] = bad
            self.assertEqual(self.start(['a'])['failed'], {'a': 'server_binary_invalid'}, bad)
            self.assertEqual(self.phones['a'].shell_cmds, [])

    def test_stop_that_does_not_take_keeps_the_phone_pinned(self):
        self.start(['a'])
        self.phones['a'].stop_ignored = True
        result = self.pool.stop()
        self.assertEqual((result['state'], result['failed']), ('uncertain', {'a': 'stop_unconfirmed'}))
        self.assertIn('serial-a', self.reg.leases)

    def test_start_that_never_answers_is_stopped_again(self):
        self.phones['a'].start_hangs = True
        result = self.start(['a'])
        self.assertEqual((result['started'], result['failed']), ([], {'a': 'start_unconfirmed'}))
        self.assertTrue(any(c.startswith('pkill') for c in self.phones['a'].shell_cmds))
        self.assertEqual(self.reg.leases, {})

    def test_preflight_refusals(self):
        cases = (('variant', None, 'server_variant_unknown'), ('variant', 'v86; reboot', 'server_variant_unknown'), ('binary_present', False, 'server_binary_missing'),
                 ('cores', 'x\n', 'cores_unknown'), ('shell_running', True, 'unowned_shell_server_running'))
        for attr, value, reason in cases:
            self.setUp()
            setattr(self.phones['a'], attr, value)
            result = self.start(['a'])
            self.assertEqual(result['failed'], {'a': reason}, attr)
            self.assertEqual([c for c in self.phones['a'].shell_cmds if c.startswith('export')], [], attr)
            self.assertEqual(self.reg.leases, {}, attr)

    def test_service_restart_adopts_a_running_shell_copy_and_releases_a_dead_one(self):
        self.start(['a'])
        again = self.make()
        self.assertEqual(again.recover(), {'state': 'active'})
        self.assertEqual([r['id'] for r in again.ready()], ['a'])
        self.phones['a'].shell_running = False
        again = self.make()
        self.assertEqual(again.recover(), {'state': 'stopped'})
        self.assertEqual(self.reg.leases, {})

    def test_watch_releases_a_shell_copy_whose_process_is_gone(self):
        self.start(['a'])
        self.assertEqual(self.pool.watch(), {'a': True})
        self.phones['a'].shell_running = False
        self.assertEqual(self.pool.watch(), {'a': None})
        self.assertEqual(self.reg.leases, {})


class ShellCoresTests(unittest.TestCase):
    def test_strong_cores_of_real_phones(self):
        self.assertEqual(rp.shell_cores(PIXEL_CORES), {'cpu_threads': 4, 'batch_threads': 4, 'mask': 'f0'})
        # two strong cores (Dimensity 700: six small at about a third of the capacity)
        self.assertEqual(rp.shell_cores(''.join('%d 330\n' % i for i in range(6)) + '6 1024\n7 1024\n'), {'cpu_threads': 2, 'batch_threads': 2, 'mask': 'c0'})
        # all cores alike
        self.assertEqual(rp.shell_cores('0 1024\r\n1 1024\r\n'), {'cpu_threads': 2, 'batch_threads': 2, 'mask': '3'})

    def test_unusable_listings(self):
        for bad in (None, '', 'x y\n', '0 \n1 \n', '0 0\n', '0 5\n0 5\n', '99 5\n'):
            self.assertIsNone(rp.shell_cores(bad), repr(bad))


class LayerSplitTests(unittest.TestCase):
    def test_layers_follow_speed_within_the_caps(self):
        # OnePlus, Flip4, Blackview as measured: 136, 114 and 72 tok/s; caps from their free memory
        self.assertEqual(rp.weighted_layer_counts(32, [136.4, 114.3, 71.7], [11, 10, 15]), [11, 10, 11])
        self.assertEqual(rp.weighted_layer_counts(32, [136.4, 114.3, 71.7], [32, 32, 32]), [14, 11, 7])
        self.assertEqual(rp.weighted_layer_counts(3, [9.0, 1.0, 1.0], [5, 5, 5]), [1, 1, 1])
        self.assertEqual(sum(rp.weighted_layer_counts(33, [1.0, 2.0], [20, 20])), 33)

    def test_unusable_input_gives_no_split(self):
        for layers, weights, caps in ((32, [1.0, 1.0], [10, 10]), (1, [1.0, 1.0], [5, 5]), (8, [1.0, 0], [5, 5]), (8, [1.0], [5, 5]), (8, [], []), (8, [1.0, 1.0], [0, 9]), ('8', [1.0], [9])):
            self.assertIsNone(rp.weighted_layer_counts(layers, weights, caps), (layers, weights, caps))


class TuningTests(unittest.TestCase):
    def test_batch_threads_follow_the_fast_cores_on_phones_with_four_of_them(self):
        self.assertEqual(rp.thread_tuning(TUNING), {'cpu_threads': 4, 'batch_threads': 4, 'poll': 100})

    def test_phones_with_two_fast_cores_keep_the_app_default(self):
        self.assertEqual(rp.thread_tuning(dict(TUNING, default_cpu_threads=2)), {'cpu_threads': 2, 'batch_threads': 8, 'poll': 100})

    def test_unusable_capabilities_give_no_settings(self):
        for bad in (None, {}, {'supported': False}, dict(TUNING, max_threads='8'), dict(TUNING, default_cpu_threads=9), dict(TUNING, default_poll=101), dict(TUNING, default_batch_threads=0)):
            self.assertIsNone(rp.thread_tuning(bad))

    def test_kept_setting_is_dropped_when_it_wants_more_threads_than_fast_cores(self):
        kept = {'cpu_threads': 4, 'batch_threads': 4, 'poll': 100}
        derived = {'cpu_threads': 3, 'batch_threads': 7, 'poll': 100}
        # The Pixel after the app update: three fast cores allowed, a kept setting of four threads.
        self.assertEqual(rp.usable_tuning(kept, derived), derived)
        self.assertEqual(rp.usable_tuning(kept, dict(derived, cpu_threads=4)), kept)
        self.assertEqual(rp.usable_tuning(dict(kept, cpu_threads=2), derived), dict(kept, cpu_threads=2))
        # nothing known about the phone: the kept setting stays; nothing kept: the derived one
        self.assertEqual(rp.usable_tuning(kept, None), kept)
        self.assertEqual(rp.usable_tuning(None, derived), derived)
        self.assertIsNone(rp.usable_tuning(None, None))
        self.assertEqual(rp.usable_tuning({'poll': 50}, derived), {'poll': 50})


if __name__ == '__main__':
    unittest.main()
