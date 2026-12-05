import contextlib
import io
import json
import re
import tempfile
import threading
import unittest
from pathlib import Path

import oci_image
import phone_exec
import workloads as wl

BASE = wl.BASE
LOCKS = {}


@contextlib.contextmanager
def lock(path, timeout=30):
    held = LOCKS.setdefault(str(path), threading.Lock())
    if not held.acquire(timeout=timeout) if timeout > 0 else not held.acquire(blocking=False):
        raise TimeoutError('busy')
    try:
        yield
    finally:
        held.release()


class FakePhones:
    """Three phones that understand the scripts the module sends, by their first line."""

    def __init__(self):
        self.slot = {'A': '10.0.0.1:5555', 'B': '10.0.0.2:5555', 'C': '10.0.0.3:5555'}
        self.up = {'A', 'B', 'C'}
        self.proot = {'A': True, 'B': True, 'C': False}
        self.abi = {'A': 'arm64-v8a', 'B': 'arm64-v8a', 'C': 'armeabi-v7a'}
        self.wrong_clock = set()   # phones on which our Linux programs read a nonsense time
        self.memory = {'A': 4 << 30, 'B': 3 << 30, 'C': 2 << 30}
        self.marks = {}            # (phone, path) -> text
        self.procs = {}            # (phone, service id) -> pid
        self.installed = {}        # phone -> set of packages
        self.app_up = {}           # phone -> set of packages
        self.programs = set()      # (phone, service id)
        self.pushed = []           # (phone, remote, text or None)
        self.calls = []            # (kind, phone, text)
        self.dies = set()          # (phone, service id): the process ends at once
        self.broken_packages = False
        self.strays = set()        # (phone, folder): service folders nobody put into the state
        self.never = set()
        self.pid = 100

    def _need(self, phone):
        if phone not in self.up:
            raise phone_exec.ExecError('offline')

    def slots(self):
        return dict(self.slot)

    def state(self, phone):
        return 'online' if phone in self.up else 'offline'

    def never_wake(self, phone):
        return phone in self.never

    def host(self, phone):
        self._need(phone)
        return self.slot[phone].split(':')[0]

    def info(self, phone):
        self._need(phone)
        return {'memory_available_bytes': self.memory[phone]}

    def push(self, phone, local, remote, timeout=900):
        self._need(phone)
        body = None
        if str(local).endswith('.sh'):
            body = Path(local).read_text(encoding='utf-8')
        self.pushed.append((phone, remote, body))

    def sh(self, phone, command, timeout=30, limit=None):
        self._need(phone)
        self.calls.append(('sh', phone, command))
        out = ''
        if command == 'getprop ro.product.cpu.abi':
            out = self.abi[phone] + '\n'
        elif command.startswith('cat ') and command.endswith(' 2>/dev/null'):
            out = self.marks.get((phone, command[4:-12]), '')
        elif 'echo ' in command and '/rt/VERSION' in command:
            self.marks[(phone, BASE + '/rt/VERSION')] = re.search(r"echo (\S+) > ", command).group(1).strip("'")
        elif command == 'ls ' + BASE + '/wl 2>/dev/null':
            out = '\n'.join(sorted({i for p, i in self.procs if p == phone} | {i for p, i in self.strays if p == phone})) + '\n'
        elif command.startswith(BASE + '/rt/busybox rm -rf ' + BASE + '/wl/'):
            ident = command.rsplit('/', 1)[1]
            self.procs.pop((phone, ident), None)
            self.strays.discard((phone, ident))
            self.marks = {k: v for k, v in self.marks.items() if not (k[0] == phone and ('/wl/' + ident + '/') in k[1])}
        elif '/bb/sh -c ' in command:
            out = 'ran-bb: ' + command.split('/bb/sh -c ', 1)[1] + '\n'
        elif '/toolbox/enter.sh /bin/sh -c' in command:
            if 'apk add' in command and self.broken_packages:
                return {'exit': 1, 'output': 'ERROR: unable to select packages:\n  nope (no such package)\n', 'truncated': False}
            if (phone, BASE + '/toolbox/enter.sh') not in {(p, r) for p, r, _ in self.pushed}:
                return {'exit': 127, 'output': 'sh: ' + BASE + '/toolbox/enter.sh: No such file or directory\n', 'truncated': False}
            if 'apk del' in command:
                self.programs = {x for x in self.programs if not (x[0] == phone and command.rstrip().endswith('.programs/' + x[1]))}
            out = 'ran: ' + command.split('-c ', 1)[1] + '\n'
        elif '.programs/' in command and command.startswith('echo '):
            self.programs.add((phone, command.rsplit('/', 1)[1]))
        elif 'tail -n' in command:
            out = 'line one\nline two\n'
        return {'exit': 0, 'output': out, 'truncated': False}

    def script(self, phone, source, timeout=60, limit=None):
        self._need(phone)
        self.calls.append(('script', phone, source))
        head = source.splitlines()[0].split()
        op = head[2]
        if op == 'probe':
            out = ('code=7\n' if self.proot[phone] else 'code=1\n') + 'clock=%d phone=1796464428\n' % (-2209075200 if phone in self.wrong_clock else 1796464427)
        elif op == 'unpack':
            target = re.search(r'tar -xf (\S+)\.tar', source).group(1)
            self.marks[(phone, target + '/.image')] = re.search(r"echo (\S+) > \S+/\.image", source).group(1).strip("'")
            out = 'unpack=0\n'
        elif op == 'start':
            if (phone, head[3]) in self.dies:
                out = 'started=none\nsh: boom: not found\n'
            else:
                self.pid += 1
                self.procs[(phone, head[3])] = self.pid
                out = 'started=%d\n' % self.pid
        elif op == 'stop':
            self.procs.pop((phone, head[3]), None)
            out = 'stopped\n'
        elif op == 'observe':
            lines = []
            for ident in re.findall(r'cat \$B/wl/([a-z0-9-]+)/pid', source):
                pid = self.procs.get((phone, ident))
                lines.append('seen %s up %d 2048' % (ident, pid) if pid else 'seen %s down 0 0' % ident)
            for package, ident in re.findall(r'if pidof (\S+) > /dev/null; then echo "seen ([a-z0-9-]+) up', source):
                lines.append('seen %s %s 0 0' % (ident, 'up' if package in self.app_up.get(phone, set()) else 'down'))
            for package, ident in re.findall(r'if pm path (\S+) \| grep -q package:; then echo "seen ([a-z0-9-]+) up', source):
                lines.append('seen %s %s 0 0' % (ident, 'up' if package in self.installed.get(phone, set()) else 'down'))
            for ident in re.findall(r'\.programs/([a-z0-9-]+) \]', source):
                lines.append('seen %s %s 0 0' % (ident, 'up' if (phone, ident) in self.programs else 'down'))
            out = '\n'.join(lines + ['observed']) + '\n'
        else:
            raise AssertionError('unknown script: ' + source[:60])
        return {'exit': 0, 'output': out, 'truncated': False}

    def install(self, phone, apk, timeout=900):
        self._need(phone)
        self.calls.append(('install', phone, str(apk)))
        self.installed.setdefault(phone, set()).add('pkg.from.apk')

    def uninstall(self, phone, package):
        self._need(phone)
        self.installed.get(phone, set()).discard(package)
        self.app_up.get(phone, set()).discard(package)

    def app_installed(self, phone, package):
        self._need(phone)
        return package in self.installed.get(phone, set())

    def start_app(self, phone, package, component=None, service=False):
        self._need(phone)
        if not service and phone in self.never:
            raise phone_exec.ExecError('refused', 'screen_must_stay_off')
        self.calls.append(('start_app', phone, package))
        self.app_up.setdefault(phone, set()).add(package)

    def stop_app(self, phone, package):
        self._need(phone)
        self.calls.append(('stop_app', phone, package))
        self.app_up.get(phone, set()).discard(package)


class Bench(unittest.TestCase):
    def setUp(self):
        LOCKS.clear()
        self.dir = tempfile.TemporaryDirectory()
        self.root = Path(self.dir.name)
        for arch in ('aarch64', 'arm'):
            (self.root / 'workloads/runtime' / arch).mkdir(parents=True)
            for name in ('busybox', 'proot', 'loader'):
                (self.root / 'workloads/runtime' / arch / name).write_bytes(b'x')
        (self.root / 'workloads/runtime/VERSION').write_text('rt-1\n')
        self.phones = FakePhones()
        self.now = [1000]
        self.fetched = []
        self.newer = set()          # images the registry has a newer build of, once someone asked again
        self.catalog = self.root / 'catalog.json'
        self.catalog.write_text(json.dumps([{'id': 'cache', 'name': 'Cache', 'category': 'Daten', 'desc': 'Zwischenspeicher',
                                             'spec': {'kind': 'container', 'image': 'redis:7-alpine', 'port': 6379, 'ramMb': 96}},
                                            {'id': 'tools', 'name': 'Werkzeuge', 'category': 'Entwicklung', 'desc': 'curl und jq', 'spec': {'kind': 'program', 'packages': ['curl', 'jq']}}]))
        self.ports = set()          # (host, port) that answer
        self.w = wl.Workloads(self.root, self.phones, lock, fetch_image=self.fetch, clock=lambda: self.now[0], catalog_path=self.catalog,
                              connect=self.connect)

    def tearDown(self):
        self.dir.cleanup()

    def fetch(self, image, arch, cache, refresh=False):
        self.fetched.append((image, arch, refresh))
        tar = self.root / 'image.tar'
        tar.write_bytes(b'tar')
        if image == 'missing:1':
            raise oci_image.ImageError('image_not_found')
        if refresh:
            self.newer.add(image)
        return {'tar': tar, 'digest': 'sha256:' + image.replace(':', '-') + ('-v2' if image in self.newer else ''), 'image': image, 'arch': arch,
                'config': {'entrypoint': ['/entry'], 'cmd': ['serve', '--all'], 'env': {'LANG': 'C', 'MODE': 'image'}, 'workdir': '/srv', 'ports': [], 'user': ''}}

    def connect(self, address, timeout):
        if address not in self.ports:
            raise OSError('refused')
        return io.BytesIO()

    def settle(self, passes=3, step=10):
        result = None
        for _ in range(passes):
            result = self.w.reconcile()
            self.now[0] += step
        return result

    def places(self, ident):
        return self.w.load()['workloads'][ident]['placements']


class Normalize(unittest.TestCase):
    def test_each_kind_gets_its_defaults(self):
        c = wl.normalize({'id': 'web', 'kind': 'container', 'image': 'nginx:alpine', 'port': 8080})
        self.assertEqual((c['replicas'], c['hosts'], c['health'], c['autostart'], c['name']), (1, 'auto', {'type': 'tcp', 'path': '/', 'grace': 30}, True, 'web'))
        p = wl.normalize({'id': 'job', 'kind': 'process', 'command': 'while true; do date; sleep 5; done'})
        self.assertEqual((p['command'], p['health']['type']), (['sh', '-c', 'while true; do date; sleep 5; done'], 'process'))
        a = wl.normalize({'id': 'agent', 'kind': 'app', 'apk': 'apk-ble-20261204/Agent.apk', 'package': 'com.x.agent', 'start': {'type': 'service', 'component': 'com.x.agent/.Svc'}})
        self.assertEqual(a['start'], {'type': 'service', 'component': 'com.x.agent/.Svc'})
        g = wl.normalize({'id': 'tools', 'kind': 'program', 'packages': ['curl']})
        self.assertEqual((g['hosts'], g['packages']), ('all', ['curl']))
        fixed = wl.normalize({'id': 'x', 'kind': 'process', 'command': ['a'], 'hosts': ['A', 'B'], 'replicas': 1})
        self.assertEqual(fixed['replicas'], 2)

    def test_wrong_fields_are_named(self):
        ok = {'id': 'web', 'kind': 'container', 'image': 'nginx:alpine'}
        for change, word in (({'id': 'Bad Id'}, 'invalid_id'), ({'kind': 'vm'}, 'invalid_kind'), ({'image': 'a b'}, 'invalid_image'), ({'port': 80}, 'invalid_port'),
                             ({'replicas': 9}, 'invalid_replicas'), ({'hosts': []}, 'invalid_hosts'), ({'hosts': ['A', 'A']}, 'invalid_hosts'), ({'env': {'1x': 'v'}}, 'invalid_env'),
                             ({'command': []}, 'invalid_command'), ({'health': {'type': 'tcp'}}, 'invalid_health'), ({'ramMb': -1}, 'invalid_ramMb'), ({'workdir': 'rel'}, 'invalid_workdir'),
                             ({'files': [{'file': 'nope'}]}, 'invalid_files'), ({'files': [{'file': '0123456789abcdef-a', 'dest': '../x'}]}, 'invalid_files'),
                             ({'surprise': 1}, 'unknown_field_surprise'), ({'autostart': 'yes'}, 'invalid_autostart')):
            with self.assertRaises(wl.WorkloadError, msg=change) as caught:
                wl.normalize(dict(ok, **change))
            self.assertEqual(str(caught.exception), word)
        for spec, word in (({'id': 'p', 'kind': 'process'}, 'invalid_command'), ({'id': 'a', 'kind': 'app', 'apk': '../x.apk', 'package': 'a.b'}, 'invalid_apk'),
                           ({'id': 'a', 'kind': 'app', 'apk': 'apk/x.apk', 'package': 'nodots'}, 'invalid_package'),
                           ({'id': 'a', 'kind': 'app', 'apk': 'apk/x.apk', 'package': 'a.b', 'start': {'type': 'service'}}, 'invalid_start'),
                           ({'id': 'a', 'kind': 'app', 'apk': 'apk/x.apk', 'package': 'a.b', 'start': {'type': 'activity', 'component': 'c.d/.M'}}, 'invalid_start'),
                           ({'id': 'g', 'kind': 'program', 'packages': ['curl; rm -rf /']}, 'invalid_packages'), ('text', 'invalid_request')):
            with self.assertRaises(wl.WorkloadError, msg=spec) as caught:
                wl.normalize(spec)
            self.assertEqual(str(caught.exception), word)


def service(**changes):
    base = wl.normalize({'id': 's', 'kind': 'process', 'command': ['run'], 'replicas': 2})
    base.update(desired='running', placements={})
    base.update(changes)
    return base


def place(state, since=0, seen=None, **more):
    return dict({'state': state, 'since': since, 'seen': since if seen is None else seen, 'fails': 0, 'error': ''}, **more)


class Plan(unittest.TestCase):
    def pick(self, *phones):
        pool = list(phones)
        return lambda n: [pool.pop(0) for _ in range(min(n, len(pool)))]

    def test_new_service_starts_on_the_best_candidates(self):
        s = service()
        self.assertEqual(wl.plan(s, {}, {'A', 'B', 'C'}, 100, self.pick('B', 'A', 'C')), [('start', 'B'), ('start', 'A')])
        self.assertEqual({p: v['state'] for p, v in s['placements'].items()}, {'B': 'pending', 'A': 'pending'})

    def test_started_copy_becomes_running_and_a_dead_one_is_retried_with_growing_delay(self):
        s = service(replicas=1, placements={'A': place('starting', 90)})
        self.assertEqual(wl.plan(s, {'A': 'up'}, {'A'}, 100, self.pick()), [])
        self.assertEqual(s['placements']['A']['state'], 'running')
        self.assertEqual(wl.plan(s, {'A': 'down'}, {'A'}, 200, self.pick()), [])
        a = s['placements']['A']
        self.assertEqual((a['state'], a['fails'], a['retryAt'], a['error']), ('failed', 1, 215, 'Prozess beendet'))
        self.assertEqual(wl.plan(s, {'A': 'down'}, {'A'}, 214, self.pick()), [])
        self.assertEqual(wl.plan(s, {'A': 'down'}, {'A'}, 215, self.pick()), [('start', 'A')])
        self.assertEqual([wl.retry_delay(n) for n in (1, 2, 3, 6, 20)], [15, 30, 60, 300, 300])

    def test_phone_gone_too_long_loses_its_copy_which_moves_and_is_cleaned_on_return(self):
        s = service(replicas=1, placements={'A': place('running', 0, seen=100)})
        self.assertEqual(wl.plan(s, {}, {'B'}, 100 + wl.LOST_SECONDS, self.pick('B')), [])
        self.assertEqual(s['placements']['A']['state'], 'running')
        self.assertEqual(wl.plan(s, {}, {'B'}, 101 + wl.LOST_SECONDS, self.pick('B')), [('start', 'B')])
        self.assertEqual(s['placements']['A']['state'], 'lost')
        s['placements']['B']['state'] = 'running'
        back = wl.plan(s, {'A': 'up', 'B': 'up'}, {'A', 'B'}, 500, self.pick())
        self.assertEqual(back, [('remove', 'A')])
        s2 = service(replicas=1, placements={'A': place('lost', 0, seen=100), 'B': place('running', 300)})
        self.assertEqual(wl.plan(s2, {'A': 'down', 'B': 'up'}, {'A', 'B'}, 500, self.pick()), [('remove', 'A')])

    def test_fixed_phones_wait_for_their_phone_instead_of_moving(self):
        s = service(hosts=['A', 'B'], replicas=2, placements={'A': place('running', 0, seen=0)})
        actions = wl.plan(s, {}, {'B', 'C'}, 1000, self.pick('C'))
        self.assertEqual(actions, [('start', 'B')])
        self.assertEqual(s['placements']['A']['state'], 'lost')
        self.assertNotIn('C', s['placements'])

    def test_stopping_and_removing(self):
        s = service(desired='stopped', placements={'A': place('running'), 'B': place('stopped'), 'C': place('failed')})
        self.assertEqual(sorted(wl.plan(s, {'A': 'up'}, {'A', 'B'}, 10, self.pick())), [('stop', 'A')])
        s = service(desired='stopped', removing=True, placements={'A': place('running'), 'B': place('stopped')})
        self.assertEqual(wl.plan(s, {}, {'A'}, 10, self.pick()), [('remove', 'A')])
        s = service(desired='stopped', removing=True, placements={})
        self.assertEqual(wl.plan(s, {}, set(), 10, self.pick()), [('drop', '')])

    def test_move_keeps_the_old_copy_until_the_new_one_runs(self):
        s = service(replicas=1, placements={'A': place('running', retire=True), 'B': place('pending')})
        self.assertEqual(wl.plan(s, {'A': 'up'}, {'A', 'B'}, 10, self.pick()), [('start', 'B')])
        s['placements']['B']['state'] = 'starting'
        self.assertEqual(wl.plan(s, {'A': 'up', 'B': 'up'}, {'A', 'B'}, 20, self.pick()), [('remove', 'A')])

    def test_scaling_down_retires_the_newest_and_scaling_up_adds(self):
        s = service(replicas=1, placements={'A': place('running', 10), 'B': place('running', 50)})
        self.assertEqual(wl.plan(s, {'A': 'up', 'B': 'up'}, {'A', 'B'}, 100, self.pick()), [('remove', 'B')])
        s = service(replicas=3, placements={'A': place('running', 10)})
        self.assertEqual(wl.plan(s, {'A': 'up'}, {'A', 'B', 'C'}, 100, self.pick('C', 'B')), [('start', 'C'), ('start', 'B')])

    def test_phone_that_keeps_failing_is_given_up_when_another_can_take_over(self):
        s = service(replicas=1, placements={'A': place('failed', 0, fails=wl.MAX_FAILS, retryAt=10 ** 9)})
        self.assertEqual(wl.plan(s, {'A': 'down'}, {'A', 'B'}, 100, self.pick('B')), [('start', 'B'), ('remove', 'A')])
        alone = service(replicas=1, placements={'A': place('failed', 0, fails=wl.MAX_FAILS, retryAt=50)})
        self.assertEqual(wl.plan(alone, {'A': 'down'}, {'A'}, 100, self.pick()), [('start', 'A')])

    def test_port_that_does_not_answer_counts_after_the_grace_time_and_needs_a_restart(self):
        s = service(replicas=1, port=8080, health={'type': 'tcp', 'path': '/', 'grace': 30}, placements={'A': place('running', 100)})
        self.assertEqual(wl.plan(s, {'A': 'unhealthy'}, {'A'}, 120, self.pick()), [])
        self.assertEqual(s['placements']['A']['state'], 'running')
        wl.plan(s, {'A': 'unhealthy'}, {'A'}, 131, self.pick())
        self.assertEqual((s['placements']['A']['state'], s['placements']['A']['error']), ('failed', 'Port antwortet nicht'))
        wl.plan(s, {'A': 'up'}, {'A'}, 140, self.pick())
        self.assertEqual(s['placements']['A']['state'], 'failed')      # alive is not enough; it is started again
        self.assertEqual(wl.plan(s, {'A': 'up'}, {'A'}, 131 + 15, self.pick()), [('start', 'A')])

    def test_stopped_copy_of_a_wanted_service_is_started_not_duplicated(self):
        s = service(replicas=1, placements={'A': place('stopped')})
        self.assertEqual(wl.plan(s, {'A': 'down'}, {'A', 'B'}, 10, self.pick('B')), [('start', 'A')])

    def test_program_goes_to_every_capable_phone(self):
        s = service(kind='program', hosts='all', packages=['curl'], placements={'A': place('running')})
        self.assertEqual(wl.plan(s, {'A': 'up'}, {'A', 'B'}, 10, self.pick('B')), [('start', 'B')])


class Containers(Bench):
    def test_container_is_fetched_unpacked_and_started_under_proot(self):
        self.w.create({'id': 'web', 'kind': 'container', 'image': 'nginx:alpine', 'env': {'MODE': 'mine'}, 'command': ['serve', '--port', '8080'], 'ramMb': 100}, 'codex')
        self.assertTrue(self.w.reconcile().startswith('ok'))
        places = self.places('web')
        self.assertEqual(list(places), ['A'])                        # most free memory, proot works
        self.assertEqual(places['A']['state'], 'starting')
        self.assertEqual(self.fetched, [('nginx:alpine', 'aarch64', False)])
        remotes = [r for p, r, _ in self.phones.pushed if p == 'A']
        self.assertIn(BASE + '/rt/proot', remotes)
        self.assertIn(BASE + '/wl/web/rootfs.tar', remotes)
        launcher = next(body for p, r, body in self.phones.pushed if r == BASE + '/wl/web/run.sh')
        self.assertIn('echo $$ > ' + BASE + '/wl/web/pid', launcher)
        self.assertIn("exec $R/proot -0 --link2symlink --kill-on-exit -r " + BASE + "/wl/web/rootfs -b /dev -b /proc -b /sys -b " + BASE + "/wl/web/vol:/data -b " + BASE + "/wl/web/log:/dev/stderr! -b " + BASE + "/wl/web/log:/dev/stdout! -w /srv /entry serve --port 8080", launcher)
        self.assertIn("export MODE=mine", launcher)                   # the caller's value wins over the image's
        self.assertIn("export LANG=C", launcher)
        self.assertIn('export PATH=' + wl.GUEST_PATH, launcher)
        start = next(text for kind, p, text in self.phones.calls if kind == 'script' and text.startswith('# cluster start web'))
        self.assertIn('setsid sh $W/run.sh > $W/log 2>&1 < /dev/null &', start)   # a simple command with all three streams redirected
        self.now[0] += 10
        self.w.reconcile()
        self.assertEqual((self.places('web')['A']['state'], self.places('web')['A']['rssKb']), ('running', 2048))
        page = self.w.page()
        self.assertEqual(page['containers'][0]['hosts'], ['A'])
        self.assertTrue(page['containers'][0]['running'])
        self.assertEqual(page['containers'][0]['address'], '')        # no port, nothing to reach
        self.assertEqual(page['tasks'][0]['status'], 'ok')

    def test_second_start_does_not_push_an_unchanged_image_again(self):
        self.w.create({'id': 'web', 'kind': 'container', 'image': 'nginx:alpine'}, 'codex')
        self.settle()
        before = sum(1 for p, r, _ in self.phones.pushed if r.endswith('rootfs.tar'))
        self.w.restart('web', 'codex')
        self.settle()
        self.assertEqual(sum(1 for p, r, _ in self.phones.pushed if r.endswith('rootfs.tar')), before)
        self.assertEqual(self.places('web')['A']['state'], 'running')

    def test_update_fetches_once_per_pass_and_pushes_the_new_image(self):
        self.w.create({'id': 'web', 'kind': 'container', 'image': 'nginx:alpine', 'replicas': 2}, 'codex')
        self.settle()
        self.fetched.clear()
        pushes = sum(1 for p, r, _ in self.phones.pushed if r.endswith('rootfs.tar'))
        self.w.update('web', 'jarvis')
        self.settle()
        self.assertEqual([f for f in self.fetched if f[2]], [('nginx:alpine', 'aarch64', True)])
        self.assertEqual(sum(1 for p, r, _ in self.phones.pushed if r.endswith('rootfs.tar')), pushes + 2)
        self.assertNotIn('refresh', self.w.load()['workloads']['web'])

    def test_phone_without_proot_gets_no_container_but_may_run_a_process(self):
        self.phones.up = {'C'}
        self.w.create({'id': 'web', 'kind': 'container', 'image': 'nginx:alpine'}, 'codex')
        self.w.create({'id': 'job', 'kind': 'process', 'command': ['sh', '-c', 'sleep 999']}, 'codex')
        self.settle()
        self.assertEqual(self.places('web'), {})
        self.assertEqual(self.places('job')['C']['state'], 'running')
        launcher = next(body for p, r, body in self.phones.pushed if r == BASE + '/wl/job/run.sh')
        self.assertIn('cd ' + BASE + '/wl/job/files', launcher)
        self.assertIn("exec sh -c 'sleep 999'", launcher)
        self.assertEqual(self.w.load()['devices']['C']['arch'], 'arm')

    def test_phone_whose_port_is_already_used_is_not_chosen(self):
        self.ports.add(('10.0.0.1', 8080))                           # the model server of that phone listens there
        self.w.create({'id': 'web', 'kind': 'container', 'image': 'nginx:alpine', 'port': 8080}, 'codex')
        self.w.reconcile()
        self.assertEqual(list(self.places('web')), ['B'])
        self.w.create({'id': 'job', 'kind': 'process', 'command': ['x']}, 'codex')      # no port, no such limit
        self.w.reconcile()
        self.assertEqual(list(self.places('job')), ['A'])

    def test_missing_image_is_reported_and_retried_later(self):
        self.w.create({'id': 'web', 'kind': 'container', 'image': 'missing:1'}, 'codex')
        self.w.reconcile()
        a = self.places('web')['A']
        self.assertEqual((a['state'], a['fails'], a['error']), ('failed', 1, 'image_not_found'))
        self.assertIn('Start fehlgeschlagen', self.w.load()['workloads']['web']['events'][-1]['text'])
        self.assertEqual(self.w.page()['tasks'][0]['status'], 'error')
        calls = len(self.fetched)
        self.now[0] += 5
        self.w.reconcile()
        self.assertEqual(len(self.fetched), calls)                    # not before the delay is over
        self.now[0] += 15
        self.w.reconcile()
        self.assertEqual(len(self.fetched), calls + 1)

    def test_process_that_ends_at_once_moves_to_another_phone_after_enough_tries(self):
        self.phones.dies.add(('A', 'job'))
        self.w.create({'id': 'job', 'kind': 'process', 'command': ['boom']}, 'codex')
        for _ in range(wl.MAX_FAILS + 3):
            self.w.reconcile()
            self.now[0] += 400
        places = self.places('job')
        self.assertEqual(places['B']['state'], 'running')
        self.assertNotIn('A', places)

    def test_port_check_restarts_a_copy_whose_port_stays_closed(self):
        self.w.create({'id': 'web', 'kind': 'container', 'image': 'nginx:alpine', 'port': 8080}, 'codex')
        self.w.reconcile()
        self.ports.add(('10.0.0.1', 8080))                           # the copy that was just started opens its port
        self.settle()
        self.assertEqual(self.places('web')['A']['state'], 'running')
        self.assertEqual(self.w.get('web')['addresses'], {'A': '10.0.0.1:8080'})
        self.assertEqual(self.w.page()['containers'][0]['address'], '10.0.0.1:8080')
        self.ports.clear()
        self.now[0] += 60
        self.w.reconcile()
        self.assertEqual(self.places('web')['A']['state'], 'failed')
        starts = sum(1 for k, p, t in self.phones.calls if k == 'script' and t.startswith('# cluster start web'))
        self.ports.add(('10.0.0.1', 8080))
        self.now[0] += 20
        self.settle()
        self.assertEqual(sum(1 for k, p, t in self.phones.calls if k == 'script' and t.startswith('# cluster start web')), starts + 1)
        self.assertEqual(self.places('web')['A']['state'], 'running')


class Failover(Bench):
    def test_copy_moves_when_its_phone_is_gone_and_the_old_phone_is_cleaned_when_it_returns(self):
        self.w.create({'id': 'web', 'kind': 'container', 'image': 'nginx:alpine'}, 'codex')
        self.settle()
        self.assertEqual(list(self.places('web')), ['A'])
        self.phones.up.discard('A')
        self.now[0] += wl.LOST_SECONDS - 40
        self.w.reconcile()
        self.assertEqual(list(self.places('web')), ['A'])              # not yet: a short gap is not a loss
        self.now[0] += 60
        self.settle()
        places = self.places('web')
        self.assertEqual((places['A']['state'], places['B']['state']), ('lost', 'running'))
        self.assertIn('A: Handy nicht erreichbar', [e['text'] for e in self.w.load()['workloads']['web']['events']])
        self.phones.up.add('A')                                        # it comes back with the old copy still running
        self.settle()
        self.assertEqual(list(self.places('web')), ['B'])
        self.assertNotIn(('A', 'web'), self.phones.procs)

    def test_copy_started_just_before_the_program_stopped_is_taken_over_not_orphaned(self):
        self.w.create({'id': 'job', 'kind': 'process', 'command': ['x']}, 'codex')
        original = self.w._start

        def dies_after_the_phone_started(service, phone, place):
            original(service, phone, place)
            raise RuntimeError('the program was stopped here')
        self.w._start = dies_after_the_phone_started
        self.assertTrue(self.w.reconcile().startswith('error: RuntimeError'))
        self.assertEqual(self.places('job')['A']['state'], 'pending')       # written down before the phone was touched
        self.assertIn(('A', 'job'), self.phones.procs)
        self.w._start = original
        self.settle()
        self.assertEqual({p: v['state'] for p, v in self.places('job').items()}, {'A': 'running'})
        self.assertEqual([k for k in self.phones.procs if k[1] == 'job'], [('A', 'job')])

    def test_folder_without_an_owner_is_removed_only_when_it_stays_unclaimed(self):
        self.w.create({'id': 'job', 'kind': 'process', 'command': ['x']}, 'codex')
        self.settle()
        self.phones.strays.update({('B', 'ghost'), ('B', 'Not_A_Service')})
        self.now[0] += wl.STRAY_SECONDS
        self.w.reconcile()
        self.assertIn(('B', 'ghost'), self.phones.strays)                    # first look: only noted
        self.now[0] += wl.STRAY_SECONDS - 5
        self.w.reconcile()
        self.assertIn(('B', 'ghost'), self.phones.strays)
        self.now[0] += wl.STRAY_SECONDS
        self.w.reconcile()
        self.assertNotIn(('B', 'ghost'), self.phones.strays)
        self.assertIn(('B', 'Not_A_Service'), self.phones.strays)            # not ours to judge
        self.assertIn(('A', 'job'), self.phones.procs)                       # a claimed folder is never touched
        self.assertEqual(self.w.load()['tasks'][0]['title'], 'Verwaiste Kopie entfernt: ghost')

    def test_folder_that_gets_an_owner_in_time_is_kept(self):
        self.w.create({'id': 'job', 'kind': 'process', 'command': ['x'], 'hosts': ['A']}, 'codex')
        self.settle()
        self.phones.strays.add(('B', 'late'))
        self.now[0] += wl.STRAY_SECONDS
        self.w.reconcile()
        self.phones.strays.discard(('B', 'late'))                            # it went away by itself
        self.now[0] += wl.STRAY_SECONDS
        self.w.reconcile()
        self.assertEqual(self.w._strays, {})

    def test_unclaimed_folder_is_cleaned_even_when_no_service_is_left(self):
        self.phones.strays.add(('B', 'ghost'))
        self.now[0] += wl.STRAY_SECONDS
        self.assertEqual(self.w.reconcile(), 'nothing_to_do')
        self.now[0] += wl.STRAY_SECONDS
        self.assertEqual(self.w.reconcile(), 'nothing_to_do')
        self.assertEqual(self.phones.strays, set())

    def test_two_reconcilers_never_run_at_once(self):
        self.w.create({'id': 'job', 'kind': 'process', 'command': ['x']}, 'codex')
        with lock(self.root / 'state' / '.workloads-reconcile.lock', 0):
            self.assertEqual(self.w.reconcile(), 'other_process_is_reconciling')
        self.assertTrue(self.w.reconcile().startswith('ok'))

    def test_a_phone_that_does_not_answer_is_treated_as_absent_for_the_pass(self):
        self.w.create({'id': 'job', 'kind': 'process', 'command': ['x']}, 'codex')
        self.settle()
        original = self.phones.script

        def flaky(phone, source, timeout=60, limit=None):
            if source.startswith('# cluster observe'):
                raise phone_exec.ExecError('timeout')
            return original(phone, source, timeout, limit)
        self.phones.script = flaky
        self.assertTrue(self.w.reconcile().startswith('ok'))
        self.assertEqual(self.places('job')['A']['state'], 'running')

    def test_pass_survives_an_unexpected_error(self):
        self.w.create({'id': 'job', 'kind': 'process', 'command': ['x']}, 'codex')
        self.phones.slots = lambda: 1 / 0
        self.assertTrue(self.w.reconcile().startswith('error: ZeroDivisionError'))
        self.assertEqual(self.w.last_pass['result'][:6], 'error:')


class Requests(Bench):
    def test_stop_start_restart_scale_move_remove(self):
        self.w.create({'id': 'job', 'kind': 'process', 'command': ['x'], 'replicas': 2}, 'codex')
        self.settle()
        self.assertEqual(sorted(self.places('job')), ['A', 'B'])
        self.assertEqual(self.w.get('job')['running'], 2)
        self.w.set_running('job', False, 'jarvis')
        self.settle()
        self.assertEqual({v['state'] for v in self.places('job').values()}, {'stopped'})
        self.assertEqual(self.phones.procs, {})
        self.w.set_running('job', True, 'jarvis')
        self.settle()
        self.assertEqual({v['state'] for v in self.places('job').values()}, {'running'})
        old = dict(self.phones.procs)
        self.w.restart('job', 'jarvis')
        self.settle()
        self.assertTrue(all(self.phones.procs[k] != old[k] for k in old))
        self.w.scale('job', 1, 'jarvis')
        self.settle()
        self.assertEqual(len(self.places('job')), 1)
        self.w.scale('job', 2, 'jarvis')
        self.settle()
        self.assertEqual(len(self.places('job')), 2)
        with self.assertRaises(wl.WorkloadError):
            self.w.scale('job', 0, 'jarvis')
        self.w.scale('job', 1, 'jarvis')
        self.settle()
        source = next(iter(self.places('job')))
        target = 'C'
        self.w.migrate('job', source, target, 'helper')
        self.settle(4)
        self.assertEqual(list(self.places('job')), ['C'])
        self.w.remove('job', 'helper')
        self.settle()
        self.assertNotIn('job', self.w.load()['workloads'])
        self.assertEqual(self.phones.procs, {})
        events = [t['title'] for t in self.w.load()['tasks']]
        self.assertTrue(any('umziehen' in e for e in events) and any('entfernt' in e for e in events))

    def test_remove_waits_for_a_phone_that_is_away_and_force_does_not(self):
        self.w.create({'id': 'job', 'kind': 'process', 'command': ['x']}, 'codex')
        self.settle()
        self.phones.up.discard('A')
        self.w.remove('job', 'codex')
        self.settle()
        self.assertTrue(self.w.load()['workloads']['job']['removing'])
        with self.assertRaises(wl.WorkloadError) as caught:
            self.w.restart('job', 'codex')
        self.assertEqual(str(caught.exception), 'service_is_being_removed')
        self.phones.up.add('A')
        self.settle()
        self.assertNotIn('job', self.w.load()['workloads'])
        self.w.create({'id': 'job2', 'kind': 'process', 'command': ['x']}, 'codex')
        self.settle()
        self.w.remove('job2', 'codex', force=True)
        self.assertNotIn('job2', self.w.load()['workloads'])

    def test_errors_for_unknown_and_duplicate(self):
        self.w.create({'id': 'job', 'kind': 'process', 'command': ['x']}, 'codex')
        for call, word in ((lambda: self.w.create({'id': 'job', 'kind': 'process', 'command': ['x']}, 'c'), 'service_exists'), (lambda: self.w.get('nope'), 'unknown_service'),
                           (lambda: self.w.restart('nope', 'c'), 'unknown_service'), (lambda: self.w.remove('nope', 'c'), 'unknown_service'),
                           (lambda: self.w.migrate('job', 'Z', 'B', 'c'), 'invalid_move'), (lambda: self.w.logs('job', lines=0), 'invalid_lines'),
                           (lambda: self.w.update('job', 'c'), 'nothing_to_update'),
                           (lambda: self.w.create({'id': 'f', 'kind': 'process', 'command': ['x'], 'files': [{'file': '0123456789abcdef-none'}]}, 'c'), 'unknown_file')):
            with self.assertRaises(wl.WorkloadError) as caught:
                call()
            self.assertEqual(str(caught.exception), word)

    def test_fixed_phones_cannot_be_scaled(self):
        self.w.create({'id': 'job', 'kind': 'process', 'command': ['x'], 'hosts': ['B']}, 'codex')
        self.settle()
        self.assertEqual(list(self.places('job')), ['B'])
        with self.assertRaises(wl.WorkloadError) as caught:
            self.w.scale('job', 2, 'c')
        self.assertEqual(str(caught.exception), 'phones_are_fixed')

    def test_request_during_a_pass_is_not_lost_and_a_vanished_service_does_not_break_the_commit(self):
        self.w.create({'id': 'job', 'kind': 'process', 'command': ['x']}, 'codex')
        original = self.w._start

        def during(service, phone, place):
            self.w.remove('job', 'codex', force=True)        # the service is deleted while the pass works on it
            return original(service, phone, place)
        self.w._start = during
        self.assertTrue(self.w.reconcile().startswith('ok'))
        self.assertEqual(self.w.load()['workloads'], {})

    def test_logs_come_from_the_phone(self):
        self.w.create({'id': 'job', 'kind': 'process', 'command': ['x']}, 'codex')
        self.settle()
        got = self.w.logs('job', lines=50)
        self.assertEqual((got['phone'], got['output']), ('A', 'line one\nline two\n'))
        with self.assertRaises(wl.WorkloadError):
            self.w.logs('job', 'C')


class FilesAndApps(Bench):
    def test_uploaded_file_reaches_the_process_folder(self):
        got = self.w.store_file('tool.sh', io.BytesIO(b'#!/bin/sh\necho hi\n'), 18)
        self.assertRegex(got['id'], r'^[0-9a-f]{16}-tool\.sh$')
        self.assertEqual(self.w.list_files(), [{'id': got['id'], 'bytes': 18}])
        self.w.create({'id': 'job', 'kind': 'process', 'command': ['sh', 'bin/tool.sh'], 'files': [{'file': got['id'], 'dest': 'bin/tool.sh', 'mode': '755'}]}, 'codex')
        self.settle()
        self.assertIn(('A', BASE + '/wl/job/files/bin/tool.sh'), [(p, r) for p, r, _ in self.phones.pushed])
        self.assertTrue(any(k == 'sh' and t == 'chmod 755 ' + BASE + '/wl/job/files/bin/tool.sh' for k, p, t in self.phones.calls))
        with self.assertRaises(wl.WorkloadError) as caught:
            self.w.delete_file(got['id'])
        self.assertEqual(str(caught.exception), 'file_in_use')
        self.w.remove('job', 'codex', force=True)
        self.w.delete_file(got['id'])
        self.assertEqual(self.w.list_files(), [])

    def test_upload_limits(self):
        for name, length, word in (('../x', 3, 'invalid_file_name'), ('ok', 0, 'invalid_file_size'), ('ok', wl.MAX_UPLOAD + 1, 'invalid_file_size')):
            with self.assertRaises(wl.WorkloadError) as caught:
                self.w.store_file(name, io.BytesIO(b'abc'), length)
            self.assertEqual(str(caught.exception), word)
        with self.assertRaises(wl.WorkloadError) as caught:
            self.w.store_file('short', io.BytesIO(b'abc'), 10)
        self.assertEqual(str(caught.exception), 'upload_incomplete')
        self.assertEqual([p.name for p in (self.root / 'workloads/files').iterdir()], [])

    def test_app_is_installed_started_as_service_and_watched(self):
        (self.root / 'apk-x').mkdir()
        (self.root / 'apk-x/agent.apk').write_bytes(b'apk')
        self.w.create({'id': 'agent', 'kind': 'app', 'apk': 'apk-x/agent.apk', 'package': 'pkg.from.apk', 'start': {'type': 'service', 'component': 'pkg.from.apk/.Svc'}, 'hosts': ['A', 'C']}, 'codex')
        self.settle()
        self.assertEqual({p: v['state'] for p, v in self.places('agent').items()}, {'A': 'running', 'C': 'running'})
        self.assertEqual(sum(1 for k, p, t in self.phones.calls if k == 'install'), 2)
        self.phones.app_up['A'].discard('pkg.from.apk')              # Android ended it
        self.settle(4, step=20)
        self.assertIn('pkg.from.apk', self.phones.app_up['A'])
        self.assertEqual(sum(1 for k, p, t in self.phones.calls if k == 'install'), 2)   # started again, not installed again
        self.w.remove('agent', 'codex')
        self.settle()
        self.assertEqual(self.phones.installed['A'], set())

    def test_app_with_a_screen_is_not_started_on_a_phone_whose_screen_must_stay_off(self):
        (self.root / 'apk-x').mkdir()
        (self.root / 'apk-x/ui.apk').write_bytes(b'apk')
        self.phones.never.add('A')
        self.w.create({'id': 'ui', 'kind': 'app', 'apk': 'apk-x/ui.apk', 'package': 'pkg.from.apk', 'start': {'type': 'activity'}, 'hosts': ['A']}, 'codex')
        self.w.reconcile()
        a = self.places('ui')['A']
        self.assertEqual((a['state'], a['error']), ('failed', 'refused: screen_must_stay_off'))

    def test_program_installs_into_the_toolbox_of_every_capable_phone_and_follows_new_phones(self):
        self.phones.up = {'A', 'C'}
        self.w.create({'id': 'tools', 'kind': 'program', 'packages': ['curl', 'jq']}, 'codex')
        self.settle()
        self.assertEqual(list(self.places('tools')), ['A'])           # C cannot run a Linux root
        self.assertIn(('A', 'tools'), self.phones.programs)
        self.assertTrue(any(k == 'sh' and "apk add --no-cache curl jq" in t for k, p, t in self.phones.calls))
        self.assertIn((wl.TOOLBOX_IMAGE, 'aarch64', False), self.fetched)
        self.phones.up.add('B')
        self.settle()
        self.assertEqual(sorted(self.places('tools')), ['A', 'B'])
        page = self.w.page()
        self.assertEqual(page['containers'], [])                      # a program is not a running service
        self.assertEqual(page['programs'], [{'id': 'tools', 'name': 'tools', 'cmd': 'apk add curl jq', 'hosts': ['A', 'B'], 'progress': 100}])

    def test_failed_package_install_names_the_reason(self):
        self.phones.broken_packages = True
        self.w.create({'id': 'tools', 'kind': 'program', 'packages': ['nope']}, 'codex')
        self.w.reconcile()
        self.assertIn('package_install_failed: nope (no such package)', self.places('tools')['A']['error'])

    def test_toolbox_runs_commands_and_is_rebuilt_when_it_is_gone(self):
        out = self.w.toolbox_exec('A', 'apk add curl && curl --version')
        self.assertEqual(out['output'], "ran: 'apk add curl && curl --version' < /dev/null\n")
        enter = next(body for p, r, body in self.phones.pushed if r == BASE + '/toolbox/enter.sh')
        self.assertIn('-r ' + BASE + '/toolbox/rootfs', enter)
        self.assertTrue(enter.rstrip().endswith('"$@"'))
        self.assertTrue(self.w.load()['devices']['A']['toolbox'])
        self.assertEqual(self.w.load()['devices']['A']['toolboxImage'], wl.TOOLBOX_IMAGE)
        builds = len(self.fetched)
        self.w.toolbox_exec('A', 'true')
        self.assertEqual(len(self.fetched), builds)
        self.phones.pushed = [x for x in self.phones.pushed if x[1] != BASE + '/toolbox/enter.sh']    # someone deleted it on the phone
        self.assertEqual(self.w.toolbox_exec('A', 'true')['exit'], 0)
        self.assertEqual(len(self.fetched), builds + 1)
        got = self.w.toolbox_exec('C', 'wget -qO- http://x | head -1')            # no Linux root there: the busybox environment answers
        self.assertEqual((got['environment'], got['output']), ('busybox', "ran-bb: 'wget -qO- http://x | head -1' < /dev/null\n"))
        call = [t for k, p, t in self.phones.calls if k == 'sh' and p == 'C'][-1]
        self.assertIn(BASE + '/rt/busybox --install -s ' + BASE + '/bb', call)
        self.assertIn('PATH=' + BASE + '/bb:$PATH', call)
        with self.assertRaises(wl.WorkloadError) as caught:
            self.w.toolbox('C')
        self.assertEqual(str(caught.exception), 'phone_cannot_run_linux_roots')
        for phone, command, word in (('A', 'reboot', 'refused_would_restart_or_cut_remote_access'), ('A', '', 'refused_empty_command')):
            with self.assertRaises(wl.WorkloadError) as caught:
                self.w.toolbox_exec(phone, command)
            self.assertEqual(str(caught.exception), word)


class Catalogue(Bench):
    def test_entries_install_and_remove(self):
        entries = {e['id']: e for e in self.w.catalog()}
        self.assertEqual((entries['cache']['kind'], entries['cache']['source'], entries['cache']['state'], entries['cache']['port']), ('docker', 'redis:7-alpine', 'available', 6379))
        self.assertEqual((entries['tools']['kind'], entries['tools']['source']), ('program', 'apk add curl jq'))
        self.w.catalog_install('cache', 'codex', replicas=2)
        self.assertEqual({e['id']: e['state'] for e in self.w.catalog()}['cache'], 'installing')
        self.w.reconcile()
        self.ports.update({('10.0.0.1', 6379), ('10.0.0.2', 6379)})
        self.settle()
        self.assertEqual({e['id']: e['state'] for e in self.w.catalog()}['cache'], 'installed')
        self.assertEqual(self.w.get('cache')['appId'], 'cache')
        with self.assertRaises(wl.WorkloadError) as caught:
            self.w.catalog_install('cache', 'codex')
        self.assertEqual(str(caught.exception), 'service_exists')
        self.w.catalog_remove('cache', 'codex')
        self.settle()
        self.assertEqual({e['id']: e['state'] for e in self.w.catalog()}['cache'], 'available')
        with self.assertRaises(wl.WorkloadError):
            self.w.catalog_remove('cache', 'codex')
        with self.assertRaises(wl.WorkloadError):
            self.w.catalog_install('nope', 'codex')

    def test_install_on_a_named_phone_and_own_entries(self):
        self.w.catalog_add({'id': 'echo', 'name': 'Echo', 'category': 'Test', 'desc': 'antwortet', 'spec': {'kind': 'process', 'command': ['busybox', 'nc', '-lk', '-p', '9000']}}, 'jarvis')
        self.w.catalog_install('echo', 'jarvis', target='B')
        self.settle()
        self.assertEqual(list(self.places('echo')), ['B'])
        self.assertEqual(self.w.load()['catalog']['echo']['addedBy'], 'jarvis')
        for bad in ({'id': 'x y'}, {'id': 'x', 'spec': {'kind': 'container'}}, {'id': 'x', 'extra': 1, 'spec': {'kind': 'process', 'command': ['a']}}, 'text'):
            with self.assertRaises(wl.WorkloadError, msg=bad):
                self.w.catalog_add(bad, 'jarvis')

    def test_unreadable_catalogue_file_is_an_empty_catalogue(self):
        self.catalog.write_text('{broken')
        self.assertEqual(self.w.catalog(), [])


class Runtime(Bench):
    def test_runtime_is_pushed_once_and_the_probe_result_is_kept(self):
        first = self.w.ensure_runtime('A')
        self.assertEqual((first['arch'], first['proot'], first['rt']), ('aarch64', True, 'rt-1'))
        pushes = len(self.phones.pushed)
        self.w.ensure_runtime('A')
        self.assertEqual(len(self.phones.pushed), pushes)
        (self.root / 'workloads/runtime/VERSION').write_text('rt-2\n')
        self.assertEqual(self.w.ensure_runtime('A')['rt'], 'rt-2')
        self.assertEqual(len(self.phones.pushed), pushes * 2)
        self.assertFalse(self.w.ensure_runtime('C')['proot'])

    def test_phone_with_a_nonsense_clock_gets_no_packages_and_containers_only_when_nothing_else_is_there(self):
        self.phones.wrong_clock.add('A')
        self.assertEqual((self.w.ensure_runtime('A')['clock'], self.w.ensure_runtime('B')['clock']), (False, True))
        self.w.create({'id': 'tools', 'kind': 'program', 'packages': ['curl']}, 'codex')
        self.w.create({'id': 'web', 'kind': 'container', 'image': 'nginx:alpine'}, 'codex')
        self.settle()
        self.assertEqual(sorted(self.places('tools')), ['A', 'B'])   # A gets its packages through the older toolbox
        self.assertIn((wl.TOOLBOX_IMAGE_OLD_CLOCK, 'aarch64', False), self.fetched)
        self.assertTrue(any(k == 'sh' and p == 'A' and "sed -i 's/https:/http:/'" in t for k, p, t in self.phones.calls))
        self.assertFalse(any(k == 'sh' and p == 'B' and 'sed -i' in t for k, p, t in self.phones.calls))
        self.assertEqual(list(self.places('web')), ['B'])            # A has more free memory but the wrong clock
        self.phones.up = {'A'}
        self.w.create({'id': 'web2', 'kind': 'container', 'image': 'nginx:alpine'}, 'codex')
        self.settle()
        self.assertEqual(list(self.places('web2')), ['A'])

    def test_toolbox_of_the_wrong_kind_is_replaced_at_the_next_use(self):
        self.w.toolbox_exec('A', 'true')
        self.phones.wrong_clock.add('A')
        self.w.ensure_runtime('A', force=True)                       # the phone turns out to read the clock wrongly
        built = len(self.fetched)
        self.w.toolbox_exec('A', 'true')
        self.assertEqual(self.fetched[built:], [(wl.TOOLBOX_IMAGE_OLD_CLOCK, 'aarch64', False)])
        self.assertEqual(self.w.load()['devices']['A']['toolboxImage'], wl.TOOLBOX_IMAGE_OLD_CLOCK)
        self.w.toolbox_exec('A', 'true')
        self.assertEqual(len(self.fetched), built + 1)

    def test_a_record_from_before_the_clock_test_is_probed_again(self):
        self.w.ensure_runtime('A')
        with self.w.state() as data:
            del data['devices']['A']['clock']
        probes = sum(1 for k, p, t in self.phones.calls if k == 'script' and t.startswith('# cluster probe'))
        self.assertTrue(self.w.ensure_runtime('A')['clock'])
        self.assertEqual(sum(1 for k, p, t in self.phones.calls if k == 'script' and t.startswith('# cluster probe')), probes + 1)

    def test_missing_runtime_on_the_controller_is_said_plainly(self):
        (self.root / 'workloads/runtime/VERSION').unlink()
        with self.assertRaises(wl.WorkloadError) as caught:
            self.w.ensure_runtime('A')
        self.assertEqual(str(caught.exception), 'runtime_missing_on_controller')

    def test_state_file_survives_garbage_and_has_no_temp_leftovers(self):
        self.w.create({'id': 'job', 'kind': 'process', 'command': ['x']}, 'codex')
        self.assertEqual([p.name for p in (self.root / 'state').iterdir() if p.name.endswith('.tmp')], [])
        (self.root / 'state/workloads.json').write_text('not json')
        self.assertEqual(self.w.list(), [])
        self.assertEqual(self.w.reconcile(), 'nothing_to_do')


if __name__ == '__main__':
    unittest.main()
