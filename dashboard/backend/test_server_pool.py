"""Tests for whole-model copies in server.py: calculator, jobs, request routing, collector, snapshot."""
import collections
import contextlib
import hashlib
import io
import json
import re
import tempfile
import time
import types
import unittest
import unittest.mock
from pathlib import Path

from test_server import s
from test_server_ui import handler

NAME = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}\.gguf$')
PROFILE = {'id': 'm.gguf', 'size_bytes': 4_000_000_000, 'sha256': 'a' * 64, 'layers': 8, 'layer_bytes': [500_000_000] * 8, 'other_bytes': 0, 'kv_bytes_per_token_layer': 0}


def core(seen=None):
    def plan(model, head, nodes, ctx, layer_counts=None):
        if seen is not None:
            seen[head] = ctx
        if nodes[0]['available_bytes'] < 5_000_000_000:
            raise ValueError('insufficient_per_node_memory')
        return {'assignments': [{'device_id': head, 'estimated_bytes': 4_200_000_000}]}
    return types.SimpleNamespace(NAME=NAME, plan=plan)


def node(name, speed, free=9_000_000_000, **over):
    base = {'id': name, 'eligible': True, 'available_bytes': free, 'rpc': '10.0.0.1:50052', 'speed': speed, 'can_coord': True, 'variant': 'v86', 'models': ['m.gguf'], 'busy': False}
    base.update(over)
    return base


class FakePool:
    def __init__(self, state='stopped', members=None, model='m.gguf'):
        self.data = {'state': state, 'model': {'id': model} if state != 'stopped' else None, 'members': dict(members or {}), 'context_tokens': 2048}
        self.calls = []
        self.start_result = None
        self.stop_result = {'state': 'stopped', 'stopped': [], 'failed': {}}
        self.seen = {}

    def start(self, model, ctx, devices):
        self.calls.append(('start', model['id'], ctx, devices))
        result = self.start_result or {'state': 'active', 'started': [d['id'] for d in devices], 'failed': {}}
        self.data.update(state='active', model={'id': model['id']}, members={name: {} for name in result['started']})
        return result

    def stop(self, only=None):
        self.calls.append(('stop', only))
        if not self.stop_result['failed']:
            self.data.update(state='stopped', model=None, members={})
        return self.stop_result

    def ready(self):
        return [{'id': name, 'host': '10.0.0.' + str(i + 1), 'port': 8081, 'slots': 4} for i, name in enumerate(sorted(self.data['members']))]

    def public(self):
        return {'state': self.data['state'], 'model_id': (self.data.get('model') or {}).get('id'), 'context_tokens': 2048, 'error': None, 'pool_id': 'p',
                'members': [{'id': name, 'state': 'ready', 'slots': 4, 'n_ctx': 2048, 'error': None, 'need_bytes': 4_200_000_000} for name in sorted(self.data['members'])]}

    def watch(self):
        return dict(self.seen)

    def owns(self, name, serial, lease):
        return name in self.data['members'] and lease.get('actor') == 'dashboard-replicas-own'


class CalculatorTests(unittest.TestCase):
    def candidates(self, nodes, rates=None, seen=None):
        with unittest.mock.patch.multiple(s, CORE=core(seen), PROFILE_CACHE={'m.gguf': dict(PROFILE)}, POOL_RATES=rates or {}):
            return s.replica_candidates('m.gguf', nodes=nodes)

    def test_every_phone_that_holds_a_whole_copy_fastest_first(self):
        seen = {}
        nodes = [node('slow', 8.0), node('fast', 20.0), node('old', 12.0, variant='v8'), node('small', 30.0, free=2_000_000_000), node('worker', 40.0, can_coord=False),
                 node('nofile', 40.0, models=[]), node('taken', 40.0, busy=True)]
        fits, left = self.candidates(nodes, seen=seen)
        self.assertEqual([x['id'] for x in fits], ['fast', 'old', 'slow'])
        self.assertEqual(left, {'small': 'insufficient_per_node_memory', 'worker': 'cannot_hold_whole_model', 'nofile': 'model_missing', 'taken': 'runs_other_model'})
        self.assertEqual((fits[0]['need_bytes'], fits[0]['measured'], fits[0]['rate']), (4_200_000_000, False, 5.0))
        # one request per copy: the memory check uses the plain context
        self.assertEqual((seen['fast'], seen['old']), (2048, 2048))

    def test_a_measured_speed_outranks_an_estimate(self):
        fits, _ = self.candidates([node('slow', 8.0), node('fast', 20.0)], rates={'m.gguf': {'slow': 9.5}})
        self.assertEqual([(x['id'], x['rate'], x['measured']) for x in fits], [('slow', 9.5, True), ('fast', 5.0, False)])

    def test_unknown_model(self):
        with unittest.mock.patch.multiple(s, CORE=core(), PROFILE_CACHE={}):
            with self.assertRaisesRegex(ValueError, 'model_unknown'):
                s.replica_candidates('m.gguf', nodes=[])

    def test_rates_file_roundtrip_ignores_junk(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'rates.json'
            self.assertEqual(s.load_pool_rates(path), {})
            with unittest.mock.patch.object(s, 'POOL_RATES', {'m.gguf': {'a': 4.5}}):
                self.assertTrue(s.save_pool_rates(path))
            self.assertEqual(s.load_pool_rates(path), {'m.gguf': {'a': 4.5}})
            path.write_text('{"m.gguf":{"a":"fast","b":-1,"c":3,"d":true},"x":5}')
            self.assertEqual(s.load_pool_rates(path), {'m.gguf': {'c': 3.0}})


class JobTests(unittest.TestCase):
    def control(self, state='stopped', model=None):
        return types.SimpleNamespace(data={'state': state, 'plan': {'model': {'id': model}} if model else None})

    def patched(self, pool, fits, control=None, **more):
        values = dict(CORE=core(), POOL=pool, CONTROL=control or self.control(), PROFILE_CACHE={'m.gguf': dict(PROFILE)}, POOL_OP_LOCK=s.threading.Lock(), CLUSTER_OP_LOCK=s.threading.Lock(),
                      UI_TASKS=collections.deque(maxlen=12), UI_TASK_SEQ=[0], UI_NOTICES=collections.deque(maxlen=6), BALANCER=s.balancer.Balancer(),
                      replica_candidates=lambda model_id, ctx=2048, nodes=None: (list(fits), {}), wait_for_fresh_sample=lambda timeout=None: True, MODEL_READY_WAIT_SECONDS=0, POOL_DRAIN_SECONDS=0)
        values.update(more)
        return unittest.mock.patch.multiple(s, **values)

    def fit(self, name, rate=5.0):
        return {'id': name, 'need_bytes': 4_200_000_000, 'rate': rate, 'measured': False}

    def test_preconditions_answer_in_words_and_never_take_the_lock(self):
        one, two = [self.fit('a')], [self.fit('a'), self.fit('b')]
        cases = [('start', 'nope.gguf', FakePool(), two, None, 'nicht im Katalog'), ('start', '../x', FakePool(), two, None, 'Unbekanntes Modell'),
                 ('start', 'm.gguf', FakePool('active', {'a': {}}), two, None, 'bereits Kopien'), ('start', 'm.gguf', FakePool(), [], None, 'auf kein bereites Handy'),
                 ('start', 'm.gguf', FakePool(), one, None, 'nur auf ein Handy'), ('stop', 'm.gguf', FakePool(), two, None, 'keine Kopien'),
                 ('start', 'm.gguf', FakePool(), two, 0, 'Ungültige Zahl'), ('start', 'm.gguf', FakePool(), two, 99, 'Ungültige Zahl')]
        for kind, model, pool, fits, limit, expected in cases:
            with self.patched(pool, fits):
                self.assertIn(expected, s.start_pool_job(kind, model, limit), (kind, model, expected))
                self.assertFalse(s.POOL_OP_LOCK.locked())
        with unittest.mock.patch.multiple(s, CORE=None, POOL=None):
            self.assertIn('nicht verfügbar', s.start_pool_job('start', 'm.gguf'))

    def test_one_free_phone_is_enough_when_the_model_already_runs_alone_elsewhere(self):
        started = []
        with self.patched(FakePool(), [self.fit('b')], control=self.control('active', 'm.gguf'), pool_job=lambda *a: started.append(a[:2])):
            self.assertIsNone(s.start_pool_job('start', 'm.gguf'))
            deadline = time.monotonic() + 2
            while not started and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertEqual(started, [('start', 'm.gguf')])
            self.assertTrue(s.POOL_OP_LOCK.locked())

    def test_an_explicit_single_copy_is_allowed(self):
        with self.patched(FakePool(), [self.fit('a')], pool_job=lambda *a: None):
            self.assertIsNone(s.start_pool_job('start', 'm.gguf', 1))

    def run_job(self, kind, pool, fits, control=None, limit=None, **more):
        with self.patched(pool, fits, control, **more):
            s.POOL_OP_LOCK.acquire()
            task = s.ui_task('M', '', 'm.gguf')
            s.pool_job(kind, 'm.gguf', task, limit)
            return task, s.POOL_OP_LOCK.locked(), s.BALANCER.snapshot(), [n['text'] for n in s.UI_NOTICES]

    def test_start_puts_copies_on_the_chosen_phones_and_feeds_the_balancer(self):
        pool = FakePool()
        task, locked, spread, _ = self.run_job('start', pool, [self.fit('fast', 6.0), self.fit('slow', 2.0)])
        self.assertEqual((task['status'], task['target'], locked), ('ok', 'fast · slow', False))
        self.assertEqual(pool.calls, [('start', 'm.gguf', 2048, [{'id': 'fast', 'need_bytes': 4_200_000_000}, {'id': 'slow', 'need_bytes': 4_200_000_000}])])
        # one request per copy although the phone app opens four slots (measured collapse with two)
        self.assertEqual([(c['id'], c['slots']) for c in spread['copies']], [('fast', 1), ('slow', 1)])

    def test_copies_that_did_not_start_are_named_with_the_reason(self):
        pool = FakePool()
        pool.start_result = {'state': 'active', 'started': ['a'], 'failed': {'b': 'thermal_hold'}}
        task, _, _, _ = self.run_job('start', pool, [self.fit('a'), self.fit('b')])
        self.assertEqual((task['status'], task['target']), ('ok', 'a · nicht gestartet: b (Gerät ist zu warm)'))

    def test_nothing_started_is_an_error_with_the_reason(self):
        pool = FakePool()
        pool.start_result = {'state': 'stopped', 'started': [], 'failed': {'a': 'model_hash_mismatch', 'b': 'model_hash_mismatch'}}
        task, locked, _, _ = self.run_job('start', pool, [self.fit('a'), self.fit('b')])
        self.assertEqual((task['status'], task['target'], locked), ('error', 'Modelldatei auf dem Handy weicht ab', False))

    def test_limit_takes_the_fastest_copies_only(self):
        pool = FakePool()
        self.run_job('start', pool, [self.fit('a'), self.fit('b'), self.fit('c')], limit=2)
        self.assertEqual([d['id'] for d in pool.calls[0][3]], ['a', 'b'])

    def test_the_phone_that_ran_the_model_alone_joins_and_is_restored_if_copies_fail(self):
        stopped, restored = [], []
        runner = types.SimpleNamespace(stop=lambda: stopped.append(1))
        with_solo = core()
        with_solo.Controller = lambda adapter: runner
        pool = FakePool()
        task, locked, _, _ = self.run_job('start', pool, [self.fit('a'), self.fit('b')], control=self.control('active', 'm.gguf'), CORE=with_solo)
        self.assertEqual((stopped, task['status'], locked), ([1], 'ok', False))
        pool = FakePool()
        pool.start_result = {'state': 'stopped', 'started': [], 'failed': {'a': 'thermal_hold'}}

        def load(kind, model_id, task):
            restored.append((kind, model_id))
            s.CLUSTER_OP_LOCK.release()
        task, locked, _, notices = self.run_job('start', pool, [self.fit('a'), self.fit('b')], control=self.control('active', 'm.gguf'), CORE=with_solo, model_job=load)
        self.assertEqual(restored, [('load', 'm.gguf')])
        self.assertIn('läuft wieder auf einem Handy', notices[0])
        self.assertIn('zu warm', notices[0])
        self.assertFalse(locked)

    def test_stop_drains_then_stops(self):
        pool = FakePool('active', {'a': {}, 'b': {}})
        task, locked, spread, _ = self.run_job('stop', pool, [])
        self.assertEqual((task['status'], pool.calls, locked), ('ok', [('stop', None)], False))
        self.assertEqual(spread['copies'], [])

    def test_unconfirmed_stop_is_reported(self):
        pool = FakePool('active', {'a': {}})
        pool.stop_result = {'state': 'uncertain', 'stopped': [], 'failed': {'a': 'stop_unconfirmed'}}
        task, locked, _, _ = self.run_job('stop', pool, [])
        self.assertEqual((task['status'], task['target'], locked), ('error', 'Stopp nicht bestätigt – Handy bleibt reserviert', False))

    def test_back_to_one_phone_stops_the_copies_and_loads_the_model_alone(self):
        loaded = []

        def load(kind, model_id, task):
            loaded.append((kind, model_id))
            s.ui_task_update(task, status='ok')
            s.CLUSTER_OP_LOCK.release()
        pool = FakePool('active', {'a': {}, 'b': {}})
        task, locked, _, notices = self.run_job('solo', pool, [], model_job=load)
        self.assertEqual((pool.calls, loaded, task['status'], locked, notices), ([('stop', None)], [('load', 'm.gguf')], 'ok', False, []))

    def test_mode_switch_maps_to_jobs(self):
        calls = []
        with unittest.mock.patch.multiple(s, POOL=FakePool(), start_pool_job=lambda kind, model, limit=None: calls.append((kind, model))):
            self.assertIsNone(s.set_model_mode('m.gguf', 'shared'))
            self.assertIsNone(s.set_model_mode('m.gguf', 'solo'))
            self.assertIn('Betriebsart', s.set_model_mode('m.gguf', 'both'))
        with unittest.mock.patch.multiple(s, POOL=FakePool('active', {'a': {}}), start_pool_job=lambda kind, model, limit=None: calls.append((kind, model))):
            self.assertIsNone(s.set_model_mode('m.gguf', 'shared'))
            s.set_model_mode('m.gguf', 'solo')
        self.assertEqual(calls, [('start', 'm.gguf'), ('solo', 'm.gguf')])

    def test_unload_and_load_know_about_copies(self):
        calls = []
        control = types.SimpleNamespace(data={'state': 'stopped', 'plan': None})
        with unittest.mock.patch.multiple(s, CORE=core(), CONTROL=control, POOL=FakePool('active', {'a': {}}), PROFILE_CACHE={'m.gguf': {}}, start_pool_job=lambda kind, model, limit=None: calls.append((kind, model))):
            self.assertIsNone(s.start_model_job('unload', 'm.gguf'))
            self.assertIn('bereits als Kopien', s.start_model_job('load', 'm.gguf'))
        self.assertEqual(calls, [('stop', 'm.gguf')])

    def load_case(self, outside, chosen, pool_answer):
        """start_model_job('load') with the calculator choosing `chosen` and the phones in `outside` started from the shell."""
        pool_calls, loads = [], []
        control = types.SimpleNamespace(data={'state': 'stopped', 'plan': None})

        def start_pool(kind, model, limit=None, only=None, precheck=True):
            pool_calls.append((kind, model, limit, only) if precheck else (kind, model, limit, only, 'no precheck'))
            return pool_answer

        def load(kind, model_id, task):
            loads.append((kind, model_id))
            s.CLUSTER_OP_LOCK.release()

        def choose(model_id):
            if chosen is None:
                raise ValueError('insufficient_per_node_memory')
            return {'model_id': model_id, 'device_ids': list(chosen)}, {}
        with self.patched(FakePool(), [], control=control, start_pool_job=start_pool, model_job=load, auto_model_request=choose, shell_runner_devices=lambda path=None: set(outside)):
            answer = s.start_model_job('load', 'm.gguf')
            deadline = time.monotonic() + 2
            while pool_answer is not None and answer is None and not loads and time.monotonic() < deadline:
                time.sleep(0.01)
            time.sleep(0.05)
        return answer, pool_calls, loads

    def test_load_on_a_phone_started_from_the_shell_becomes_one_copy(self):
        answer, pool_calls, loads = self.load_case({'px'}, ['px'], None)
        self.assertEqual((answer, pool_calls, loads), (None, [('start', 'm.gguf', 1, 'px')], []))

    def test_load_goes_through_the_app_when_the_copy_cannot_be_started_or_another_phone_is_chosen(self):
        # the pool says no: the app path takes over
        answer, pool_calls, loads = self.load_case({'px'}, ['px'], 'Kopien nicht möglich: …')
        self.assertEqual((answer, len(pool_calls), loads), (None, 1, [('load', 'm.gguf')]))
        # another phone, several phones, no plan, or no shell phones at all: the pool is not asked
        for outside, chosen in (({'px'}, ['other']), ({'px'}, ['px', 'other']), ({'px'}, None), (set(), ['px'])):
            answer, pool_calls, loads = self.load_case(outside, chosen, None)
            self.assertEqual((answer, pool_calls, loads), (None, [], [('load', 'm.gguf')]), (outside, chosen))

    def test_a_model_only_a_shell_server_can_load_always_goes_to_the_pool(self):
        calls = []
        control = types.SimpleNamespace(data={'state': 'stopped', 'plan': None})
        whole = dict(PROFILE, whole_only=True)

        def start_pool(kind, model, limit=None, only=None, precheck=True):
            calls.append((kind, model, limit, only, precheck))
            return None
        holds = [{'id': 'px', '_status_info': {'models': ['m.gguf']}}, {'id': 'other', '_status_info': {'models': ['m.gguf']}}]
        with self.patched(FakePool(), [], control=control, start_pool_job=start_pool, PROFILE_CACHE={'m.gguf': whole}, CACHE={'devices': holds},
                          shell_runner_devices=lambda path=None: {'px'}, auto_model_request=lambda m: (_ for _ in ()).throw(ValueError('insufficient_per_node_memory'))):
            self.assertIsNone(s.start_model_job('load', 'm.gguf'))
            self.assertFalse(s.CLUSTER_OP_LOCK.locked())
        # stale readings do not matter: the job is started without the quick check and measures afresh
        self.assertEqual(calls, [('start', 'm.gguf', 1, 'px', False)])
        with self.patched(FakePool(), [], control=control, start_pool_job=start_pool, PROFILE_CACHE={'m.gguf': whole}, CACHE={'devices': [{'id': 'px', '_status_info': {'models': []}}]},
                          shell_runner_devices=lambda path=None: {'px'}):
            self.assertIn('eigenen Modell-Server', s.start_model_job('load', 'm.gguf'))
        # and if its copy does not start there is no app path to fall back to
        pool = FakePool()
        pool.start_result = {'state': 'stopped', 'started': [], 'failed': {'px': 'server_binary_missing'}}
        loaded = []
        with self.patched(pool, [self.fit('px')], PROFILE_CACHE={'m.gguf': whole}, model_job=lambda *a: loaded.append(a)):
            s.POOL_OP_LOCK.acquire()
            task = s.ui_task('M', '', 'm.gguf')
            s.pool_job('start', 'm.gguf', task, 1, 'px')
        self.assertEqual((task['status'], loaded), ('error', []))

    def test_a_named_phone_is_waited_for_until_its_memory_reading_is_fresh(self):
        pool = FakePool()
        answers = [[], [], [self.fit('px')]]
        with self.patched(pool, [], replica_candidates=lambda model_id, ctx=2048, nodes=None: (list(answers.pop(0)) if answers else [self.fit('px')], {})):
            s.POOL_OP_LOCK.acquire()
            task = s.ui_task('M', '', 'm.gguf')
            s.pool_job('start', 'm.gguf', task, 1, 'px')
        self.assertEqual((task['status'], [d['id'] for d in pool.calls[0][3]]), ('ok', ['px']))

    def test_single_copy_job_takes_only_the_named_phone_and_falls_back_to_the_app(self):
        pool = FakePool()
        with self.patched(pool, [self.fit('a'), self.fit('px')]):
            s.POOL_OP_LOCK.acquire()
            task = s.ui_task('M', '', 'm.gguf')
            s.pool_job('start', 'm.gguf', task, 1, 'px')
        self.assertEqual((task['status'], [d['id'] for d in pool.calls[0][3]]), ('ok', ['px']))
        pool = FakePool()
        pool.start_result = {'state': 'stopped', 'started': [], 'failed': {'px': 'server_binary_missing'}}
        loaded = []

        def load(kind, model_id, task):
            loaded.append((kind, model_id))
            s.ui_task_update(task, status='ok')
            s.CLUSTER_OP_LOCK.release()
        with self.patched(pool, [self.fit('px')], model_job=load):
            s.POOL_OP_LOCK.acquire()
            task = s.ui_task('M', '', 'm.gguf')
            s.pool_job('start', 'm.gguf', task, 1, 'px')
            self.assertFalse(s.POOL_OP_LOCK.locked())
        self.assertEqual(loaded, [('load', 'm.gguf')])
        # the same failure without a named phone stays an error, as before
        pool = FakePool()
        pool.start_result = {'state': 'stopped', 'started': [], 'failed': {'a': 'thermal_hold', 'b': 'thermal_hold'}}
        task, _, _, _ = self.run_job('start', pool, [self.fit('a'), self.fit('b')], model_job=load)
        self.assertEqual((task['status'], len(loaded)), ('error', 1))

    def test_shell_runner_list_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'shell.json'
            self.assertEqual(s.shell_runner_devices(path), set())
            path.write_text('["Pixel9Pro", 7, null]')
            self.assertEqual(s.shell_runner_devices(path), {'Pixel9Pro'})
            for junk in ('x', '"Pixel9Pro"', '7'):
                path.write_text(junk)
                self.assertEqual(s.shell_runner_devices(path), set())
            # the object form names another server binary per phone and, if needed, per model
            path.write_text('{"Pixel9Pro": {"default": "/data/local/tmp/llama-server-master", "s.gguf": "/data/local/tmp/llama-server-sensenova", "x": 5}, "Flip4": null, "bad": 3}')
            self.assertEqual(s.shell_runner_devices(path), {'Pixel9Pro', 'Flip4', 'bad'})
            with unittest.mock.patch.object(s, 'SHELL_RUNNER_PATH', path):
                self.assertEqual(s.shell_runner_binary('Pixel9Pro', 'm.gguf'), '/data/local/tmp/llama-server-master')
                self.assertEqual(s.shell_runner_binary('Pixel9Pro', 's.gguf'), '/data/local/tmp/llama-server-sensenova')
                self.assertIsNone(s.shell_runner_binary('Flip4', 'm.gguf'))
                self.assertIsNone(s.shell_runner_binary('other', 'm.gguf'))

    def test_a_model_the_planner_cannot_read_gets_a_whole_only_profile(self):
        import struct

        def text(value):
            raw = value.encode()
            return struct.pack('<Q', len(raw)) + raw

        def reader():
            def _read(f, n):
                data = f.read(n)
                if len(data) != n: raise ValueError('truncated')
                return data
            def _unpack(f, kind): return struct.unpack('<' + kind, _read(f, struct.calcsize('<' + kind)))[0]
            def _string(f): return _read(f, _unpack(f, 'Q')).decode()
            def _value(f, kind): return _unpack(f, 'I') if kind == 4 else _string(f) if kind == 8 else None
            return types.SimpleNamespace(NAME=NAME, _read=_read, _unpack=_unpack, _string=_string, _value=_value)
        header = b'GGUF' + struct.pack('<IQQ', 3, 0, 2) + text('general.architecture') + struct.pack('<I', 8) + text('inkling2_loop') \
            + text('inkling2_loop.block_count') + struct.pack('<I', 4) + struct.pack('<I', 24)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'big.gguf'
            path.write_bytes(header + b'x' * 1000)
            with unittest.mock.patch.object(s, 'CORE', reader()):
                profile = s.whole_model_profile(path)
                self.assertEqual((profile['id'], profile['architecture'], profile['layers'], profile['whole_only']), ('big.gguf', 'inkling2_loop', 24, True))
                self.assertEqual(sum(profile['layer_bytes']) + profile['other_bytes'], profile['size_bytes'])
                self.assertEqual(profile['sha256'], hashlib.sha256(path.read_bytes()).hexdigest())
                for bad in (b'NOPE' + header[4:], header[:4] + struct.pack('<IQQ', 9, 0, 2) + header[24:], b'GGUF' + struct.pack('<IQQ', 3, 0, 0)):
                    path.write_bytes(bad)
                    with self.assertRaises(ValueError):
                        s.whole_model_profile(path)
        # such a model is planned on shell phones only and never split
        whole = dict(PROFILE, id='big.gguf', whole_only=True)
        nodes = [node('app', 9.0, models=['big.gguf']), node('px', 3.0, models=['big.gguf'])]
        with unittest.mock.patch.multiple(s, CORE=core(), PROFILE_CACHE={'big.gguf': whole}, POOL_RATES={}, shell_runner_devices=lambda path=None: {'px'}):
            request, why = s.auto_model_request('big.gguf', nodes=nodes)
            self.assertEqual((request['device_ids'], why['mode']), (['px'], 'solo'))
            fits, left = s.replica_candidates('big.gguf', nodes=nodes)
            self.assertEqual(([f['id'] for f in fits], left), (['px'], {'app': 'needs_other_server'}))
            small = [node('app', 9.0, models=['big.gguf']), node('px', 3.0, free=1_000_000_000, models=['big.gguf']), node('w', 5.0, models=['big.gguf'])]
            with self.assertRaises(ValueError):
                s.auto_model_request('big.gguf', nodes=small)
        with unittest.mock.patch.multiple(s, CORE=core(), PROFILE_CACHE={'big.gguf': whole}, POOL_RATES={}, shell_runner_devices=lambda path=None: set()):
            with self.assertRaises(ValueError):
                s.auto_model_request('big.gguf', nodes=nodes)

    def test_a_split_model_gets_its_layers_by_measured_speed(self):
        seen = []

        def plan(model, head, nodes, ctx, layer_counts=None):
            if len(nodes) < 3: raise ValueError('insufficient_per_node_memory')
            seen.append(layer_counts)
            return {'assignments': []}
        planner = types.SimpleNamespace(NAME=NAME, plan=plan, node_budget_bytes=lambda available, coordinator=False: int(available * (0.6 if coordinator else 0.5)))
        nodes = [node('a', 9.0, free=4_000_000_000), node('b', 8.0, free=4_000_000_000), node('c', 7.0, free=6_000_000_000)]
        rates = {'other.gguf': {'a': 136.4, 'b': 114.3, 'c': 71.7}}
        with unittest.mock.patch.multiple(s, CORE=planner, PROFILE_CACHE={'m.gguf': dict(PROFILE)}, POOL_RATES=rates, shell_runner_devices=lambda path=None: set()):
            request, why = s.auto_model_request('m.gguf', nodes=nodes)
        self.assertEqual(request['device_ids'], ['a', 'b', 'c'])
        self.assertEqual((sum(request['layer_counts'].values()), set(request['layer_counts'])), (8, {'a', 'b', 'c'}))
        self.assertGreaterEqual(request['layer_counts']['a'], request['layer_counts']['c'])
        self.assertEqual(seen[-1], request['layer_counts'])          # the planner checked exactly this split
        self.assertIn('layers by measured speed', why['basis'])
        # the coordinator is the fastest phone that holds the file, not the fastest phone
        holders = [node('a', 9.0, free=4_000_000_000, models=[]), node('b', 8.0, free=4_000_000_000), node('c', 7.0, free=6_000_000_000, models=[])]
        with unittest.mock.patch.multiple(s, CORE=planner, PROFILE_CACHE={'m.gguf': dict(PROFILE)}, POOL_RATES=rates, shell_runner_devices=lambda path=None: set()):
            request, why = s.auto_model_request('m.gguf', nodes=holders)
        self.assertEqual((request['coordinator_device_id'], request['device_ids'][0]), ('b', 'b'))
        # no measurement for one of the phones: the planner's own split
        with unittest.mock.patch.multiple(s, CORE=planner, PROFILE_CACHE={'m.gguf': dict(PROFILE)}, POOL_RATES={'other.gguf': {'a': 1.0}}, shell_runner_devices=lambda path=None: set()):
            request, why = s.auto_model_request('m.gguf', nodes=nodes)
        self.assertNotIn('layer_counts', request)

    def test_measured_memory_use_lets_a_large_file_fit_on_a_shell_phone(self):
        # The model's file is larger than the planner allows, but it was measured to keep 5.5 GB in memory.
        big = dict(PROFILE, id='big.gguf', size_bytes=11_600_000_000)

        def refuse(*args, **kwargs):
            raise ValueError('insufficient_per_node_memory')
        planner = types.SimpleNamespace(NAME=NAME, plan=refuse, node_budget_bytes=lambda available, coordinator=False: int(available * 0.6) - 600_000_000)
        tight = [node('px', 3.0, free=4_900_000_000, models=['big.gguf']), node('other', 9.0, free=4_900_000_000, models=['big.gguf'])]
        roomy = [node('px', 3.0, free=11_000_000_000, models=['big.gguf'])]
        with tempfile.TemporaryDirectory() as tmp:
            resident = Path(tmp) / 'resident.json'
            resident.write_text('{"big.gguf": 5500000000, "junk": "x", "neg": -1}')
            self.assertEqual(s.measured_resident(resident), {'big.gguf': 5_500_000_000})
            self.assertEqual(s.measured_resident(Path(tmp) / 'gone.json'), {})
            with unittest.mock.patch.multiple(s, CORE=planner, PROFILE_CACHE={'big.gguf': big}, POOL_RATES={}, RESIDENT_PATH=resident, shell_runner_devices=lambda path=None: {'px'}):
                # 4.9 GB free: the measured 5.5 GB does not fit either (budget 2.3 GB)
                fits, left = s.replica_candidates('big.gguf', nodes=tight)
                self.assertEqual((fits, left), ([], {'px': 'insufficient_per_node_memory', 'other': 'insufficient_per_node_memory'}))
                # 11 GB free: budget 6 GB holds the measured 5.5 GB, on the shell phone only
                fits, left = s.replica_candidates('big.gguf', nodes=roomy + [node('other', 9.0, free=11_000_000_000, models=['big.gguf'])])
                self.assertEqual(([(f['id'], f['need_bytes']) for f in fits], left), ([('px', 5_500_000_000)], {'other': 'insufficient_per_node_memory'}))
                request, why = s.auto_model_request('big.gguf', nodes=roomy)
                self.assertEqual((request['device_ids'], why['mode']), (['px'], 'solo'))
                self.assertIn('measured memory use', why['basis'])
                # a phone that does not hold the file, or runs something else, is not chosen this way
                for other in (node('px', 3.0, free=11_000_000_000, models=[]), node('px', 3.0, free=11_000_000_000, models=['big.gguf'], busy=True)):
                    with self.assertRaises(ValueError):
                        s.auto_model_request('big.gguf', nodes=[other])
            with unittest.mock.patch.multiple(s, CORE=planner, PROFILE_CACHE={'big.gguf': big}, POOL_RATES={}, RESIDENT_PATH=resident, shell_runner_devices=lambda path=None: set()):
                self.assertEqual(s.replica_candidates('big.gguf', nodes=roomy)[0], [])

    def test_strategy_is_set_saved_and_validated(self):
        spread = s.balancer.Balancer()
        settings = {'battery': True, 'radioAwake': True, 'solo': [], 'strategy': 'least'}
        saved = []
        with unittest.mock.patch.multiple(s, BALANCER=spread, UI_SETTINGS=settings, save_ui_settings=lambda path=None: saved.append(1) or True, UI_NOTICES=collections.deque(maxlen=6)):
            self.assertIsNone(s.set_strategy('rr'))
            self.assertEqual((spread.strategy, settings['strategy'], saved), ('rr', 'rr', [1]))
            self.assertIn('Unbekannte', s.set_strategy('fastest'))
            self.assertIn('Unbekannte', s.set_strategy(None))
            h, sent = handler('/api/ui/action', {'type': 'lb.setStrategy', 'payload': {'strategy': 'eco'}})
            h.ui_action()
            self.assertEqual((sent, spread.strategy), ([(200, [])], 'eco'))
            h, sent = handler('/api/ui/action', {'type': 'lb.setStrategy', 'payload': {'strategy': 'x'}})
            h.ui_action()
            self.assertEqual(sent[0][1][0]['type'], 'notice')

    def test_page_and_api_routes(self):
        calls = []
        with unittest.mock.patch.multiple(s, set_model_mode=lambda ident, mode: calls.append((ident, mode)), start_pool_job=lambda kind, model, limit=None: calls.append((kind, model, limit)) or ('Grund' if kind == 'stop' else None),
                                          UI_NOTICES=collections.deque(maxlen=6)):
            h, sent = handler('/api/ui/action', {'type': 'model.setMode', 'payload': {'id': 'm.gguf', 'mode': 'shared'}})
            h.ui_action()
            self.assertEqual(sent, [(200, [])])
            h, sent = handler('/api/pool/start', {'model_id': 'm.gguf', 'copies': 3})
            h.do_POST()
            self.assertEqual(sent, [(202, {'accepted': True})])
            h, sent = handler('/api/pool/stop', {'model_id': 'm.gguf'})
            h.do_POST()
            self.assertEqual(sent, [(409, {'error': 'refused', 'reason': 'Grund'})])
            for bad in ({'model_id': 5}, {'model_id': 'm.gguf', 'copies': '2'}, {'model_id': 'm.gguf', 'extra': 1}, []):
                h, sent = handler('/api/pool/start', bad)
                h.do_POST()
                self.assertEqual(sent, [(400, {'error': 'invalid_request'})])
            h, sent = handler('/api/pool/stop', {'model_id': 'm.gguf', 'copies': 2})
            h.do_POST()
            self.assertEqual(sent, [(400, {'error': 'invalid_request'})])
            h, sent = handler('/api/pool/start', {'model_id': 'm.gguf'}, origin='http://evil')
            h.do_POST()
            self.assertEqual(sent, [(403, {'error': 'forbidden'})])
        self.assertEqual(calls, [('m.gguf', 'shared'), ('start', 'm.gguf', 3), ('stop', 'm.gguf', None)])

    def test_state_and_plan_routes(self):
        with unittest.mock.patch.multiple(s, POOL=FakePool('active', {'a': {}}), BALANCER=s.balancer.Balancer(), CORE=core(), replica_candidates=lambda name: ([self_fit], {'b': 'model_missing'})):
            h, sent = handler('/api/pool/state')
            h.do_GET()
            self.assertEqual((sent[0][0], sent[0][1]['pool']['state'], sent[0][1]['slots_per_copy']), (200, 'active', s.POOL_SLOTS_PER_COPY))
            h, sent = handler('/api/pool/plan?model=m.gguf')
            h.do_GET()
            self.assertEqual(sent, [(200, {'model_id': 'm.gguf', 'copies': [{'device_id': 'a', 'estimated_bytes': 1, 'tokens_per_second': 4.57, 'measured': True}], 'left_out': {'b': 'model_missing'}})])
            h, sent = handler('/api/pool/plan?model=../x')
            h.do_GET()
            self.assertEqual(sent, [(400, {'error': 'invalid_query'})])
        with unittest.mock.patch.object(s, 'POOL', None):
            h, sent = handler('/api/pool/state')
            h.do_GET()
            self.assertEqual(sent, [(503, {'error': 'controller_unavailable'})])


self_fit = {'id': 'a', 'need_bytes': 1, 'rate': 4.567, 'measured': True}


class WatchTests(unittest.TestCase):
    def test_health_telemetry_and_measured_speeds_reach_balancer_and_calculator(self):
        pool = FakePool('active', {'a': {}, 'b': {}, 'c': {}})
        pool.seen = {'a': True, 'b': False, 'c': None}
        spread = s.balancer.Balancer()
        spread.configure([{'id': 'a', 'slots': 1, 'rate': 1.0}, {'id': 'b', 'slots': 1, 'rate': 1.0}, {'id': 'c', 'slots': 1, 'rate': 1.0}])
        name = spread.acquire()
        spread.release(name, seconds=2, tokens=10, rate=4.0)
        metrics = {k: s.metric() for k in s.METRICS}
        metrics.update(battery_percent=s.metric(55, 'x', 't'), temperature_c=s.metric(41.0, 'x', 't'), thermal_status=s.metric(2, 'x', 't'))
        devices = [{'id': 'a', 'metrics': metrics, '_status_info': {'charging': False}}]
        rates, saved, synced, cut, heal, fails = {}, [], [], [], {}, {}
        with unittest.mock.patch.multiple(s, POOL=pool, BALANCER=spread, CACHE={'devices': devices}, POOL_RATES=rates, POOL_RATES_STATE={'saved': 0.0, 'dirty': False}, POOL_OP_LOCK=s.threading.Lock(),
                                          save_pool_rates=lambda path=None: saved.append(1) or True, sync_balancer=lambda: synced.append(1), UI_NOTICES=collections.deque(maxlen=6),
                                          POOL_FAILS=fails, POOL_HEAL=heal, cut_copy=lambda name: cut.append(name), heal_enabled=lambda: False):
            s.pool_watch_step()
            notices = [n['text'] for n in s.UI_NOTICES]
            self.assertEqual((cut, fails, sorted(heal)), (['c'], {'b': 1}, ['c']))
            pool.seen = {'a': True, 'b': False}
            s.pool_watch_step()
            self.assertEqual(cut, ['c'])
            s.pool_watch_step()
            # the third missed answer in a row cuts what is still waiting on that copy
            self.assertEqual((cut, fails), (['c', 'b'], {'b': 3}))
            pool.seen = {'a': True, 'b': True}
            s.pool_watch_step()
            self.assertEqual(fails, {})
        state = {c['id']: c for c in spread.snapshot()['copies']}
        self.assertEqual((state['a']['healthy'], state['b']['healthy']), (True, True))
        self.assertEqual((spread.backends['a']['battery'], spread.backends['a']['temp'], spread.backends['a']['throttled'], spread.backends['a']['charging']), (55, 41.0, True, False))
        self.assertEqual((rates, saved, synced), ({'m.gguf': {'a': 5.0}}, [1], [1]))
        self.assertIn('c', notices[0])

    def test_a_capped_clock_counts_as_throttled_for_the_balancer(self):
        pool = FakePool('active', {'a': {}, 'b': {}})
        pool.seen = {'a': True, 'b': True}
        spread = s.balancer.Balancer()
        spread.configure([{'id': 'a', 'slots': 1, 'rate': 1.0}, {'id': 'b', 'slots': 1, 'rate': 1.0}])
        cool = {k: s.metric() for k in s.METRICS}
        cool.update(battery_percent=s.metric(80, 'x', 't'), temperature_c=s.metric(36.0, 'x', 't'), thermal_status=s.metric(0, 'x', 't'))
        devices = [{'id': 'a', 'metrics': cool, '_status_info': {'charging': True}, '_clock_cap': {'percent': 69, 'capped': True}},
                   {'id': 'b', 'metrics': cool, '_status_info': {'charging': True}, '_clock_cap': {'percent': 100, 'capped': False}}]
        with unittest.mock.patch.multiple(s, POOL=pool, BALANCER=spread, CACHE={'devices': devices}, POOL_RATES={}, POOL_RATES_STATE={'saved': 0.0, 'dirty': False}, POOL_OP_LOCK=s.threading.Lock(),
                                          sync_balancer=lambda: None, UI_NOTICES=collections.deque(maxlen=6), POOL_FAILS={}, POOL_HEAL={}, cut_copy=lambda name: None, heal_enabled=lambda: False):
            s.pool_watch_step()
        self.assertEqual((spread.backends['a']['throttled'], spread.backends['b']['throttled']), (True, False))

    def test_a_lost_single_copy_is_started_again_at_most_three_times(self):
        started, restarts = [], []

        def lose(pool):
            pool.data.update(state='active', model={'id': 'm.gguf'}, members={'px': {}})
            pool.seen = {'px': None}
            original = pool.watch

            def watch():
                pool.data.update(state='stopped', model=None, members={})    # what the real pool does when its last copy is gone
                return original()
            pool.watch = watch
        for healing, expected in ((True, [('start', 'm.gguf', 1, 'px', False)] * 3), (False, [])):
            started.clear(); restarts.clear()
            with unittest.mock.patch.multiple(s, BALANCER=s.balancer.Balancer(), CACHE={'devices': []}, POOL_RATES={}, POOL_RATES_STATE={'saved': 0.0, 'dirty': False}, POOL_OP_LOCK=s.threading.Lock(),
                                              sync_balancer=lambda: None, UI_NOTICES=collections.deque(maxlen=6), POOL_FAILS={}, POOL_HEAL={}, cut_copy=lambda name: None, heal_enabled=lambda: healing,
                                              POOL_SOLO_RESTARTS=restarts, start_pool_job=lambda kind, model, limit=None, only=None, precheck=True: started.append((kind, model, limit, only, precheck))):
                for i in range(5):
                    pool = FakePool()
                    lose(pool)
                    with unittest.mock.patch.object(s, 'POOL', pool):
                        s.pool_watch_step()
                notices = [n['text'] for n in s.UI_NOTICES]
            self.assertEqual(started, expected, healing)
            self.assertEqual(any('neu gestartet' in n for n in notices), healing)

    def test_a_lost_copy_is_started_again_when_self_healing_is_on(self):
        pool = FakePool('active', {'a': {}})
        added = []
        pool.add = lambda devices: added.append(devices) or {'state': 'active', 'started': [d['id'] for d in devices], 'failed': {}}
        heal = {'b': {'due': 0.0, 'tries': 0}, 'later': {'due': time.monotonic() + 999, 'tries': 0}}
        lock = s.threading.Lock()
        fits = [{'id': 'b', 'need_bytes': 7, 'rate': 1.0, 'measured': False}, {'id': 'x', 'need_bytes': 7, 'rate': 1.0, 'measured': False}]
        common = dict(POOL=pool, BALANCER=s.balancer.Balancer(), CACHE={'devices': []}, POOL_OP_LOCK=lock, POOL_HEAL=heal, POOL_FAILS={}, UI_NOTICES=collections.deque(maxlen=6),
                      replica_candidates=lambda model_id, ctx=2048, nodes=None: (list(fits), {}), sync_balancer=lambda: None, PROFILE_CACHE={})
        with unittest.mock.patch.multiple(s, heal_enabled=lambda: False, **common):
            s.pool_watch_step()
            self.assertEqual((added, lock.locked()), ([], False))
        with unittest.mock.patch.multiple(s, heal_enabled=lambda: True, **common):
            s.pool_watch_step()
            deadline = time.monotonic() + 2
            while (lock.locked() or not added) and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertEqual(added, [[{'id': 'b', 'need_bytes': 7}]])
            self.assertEqual((sorted(heal), lock.locked()), (['later'], False))
            self.assertIn('läuft wieder auf b', s.UI_NOTICES[0]['text'])

    def test_healing_gives_up_after_a_few_tries_and_says_why(self):
        pool = FakePool('active', {'a': {}})
        heal = {'b': {'due': 0.0, 'tries': s.POOL_HEAL_ATTEMPTS - 1}, 'c': {'due': 0.0, 'tries': 0}}
        lock = s.threading.Lock()
        lock.acquire()
        with unittest.mock.patch.multiple(s, POOL=pool, POOL_OP_LOCK=lock, POOL_HEAL=heal, UI_NOTICES=collections.deque(maxlen=6), sync_balancer=lambda: None,
                                          replica_candidates=lambda model_id, ctx=2048, nodes=None: ([], {'b': 'thermal_hold', 'c': 'model_missing'})):
            s.pool_heal_job(['b', 'c'])
            self.assertEqual((sorted(heal), heal['c']['tries'], lock.locked()), (['c'], 1, False))
            self.assertGreater(heal['c']['due'], time.monotonic() + s.POOL_HEAL_SECONDS)
            self.assertIn('kommt nicht zurück (Gerät ist zu warm)', s.UI_NOTICES[0]['text'])

    def test_cut_closes_only_the_connections_of_that_copy(self):
        closed = []
        with unittest.mock.patch.multiple(s, POOL_SOCKETS={'a': {'s1', 's2'}, 'b': {'s3'}}, shutdown_socket=closed.append):
            self.assertEqual(s.cut_copy('a'), 2)
            self.assertEqual(s.cut_copy('zz'), 0)
        self.assertEqual(sorted(closed), ['s1', 's2'])

    def test_drain_cuts_what_does_not_finish_in_time(self):
        spread = s.balancer.Balancer()
        spread.configure([{'id': 'a', 'slots': 1}, {'id': 'b', 'slots': 1}])
        spread.acquire()
        cut = []
        with unittest.mock.patch.multiple(s, BALANCER=spread, cut_copy=cut.append):
            self.assertFalse(s.pool_drain(timeout=0.05))
            self.assertEqual(sorted(cut), ['a', 'b'])
            self.assertEqual([c['healthy'] for c in spread.snapshot()['copies']], [False, False])
        idle = s.balancer.Balancer()
        idle.configure([{'id': 'a', 'slots': 1}])
        with unittest.mock.patch.multiple(s, BALANCER=idle, cut_copy=cut.append):
            self.assertTrue(s.pool_drain(timeout=1))
        self.assertEqual(len(cut), 2)

    def test_fail_test_stops_a_real_copy_and_schedules_its_return(self):
        pool = FakePool('active', {'a': {}, 'b': {}})
        stopped = []

        def stop(only=None):
            stopped.append(only)
            pool.data['members'].pop(only[0])
            return {'state': 'active', 'stopped': list(only), 'failed': {}}
        pool.stop = stop
        heal, cut = {}, []
        lock = s.threading.Lock()
        tasks = collections.deque(maxlen=12)
        with unittest.mock.patch.multiple(s, POOL=pool, POOL_OP_LOCK=lock, POOL_HEAL=heal, BALANCER=s.balancer.Balancer(), UI_TASKS=tasks, UI_TASK_SEQ=[0], cut_copy=lambda name: cut.append(name) or 1,
                                          sync_balancer=lambda: None, heal_enabled=lambda: True, UI_NOTICES=collections.deque(maxlen=6)):
            self.assertIn('Modellkopie trägt', s.fail_test('zz'))
            self.assertIsNone(s.fail_test('a'))
            deadline = time.monotonic() + 2
            while lock.locked() and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertEqual((stopped, cut, sorted(heal), tasks[0]['status']), ([['a']], ['a'], ['a'], 'ok'))
            self.assertIn('1 laufende Anfrage umgeleitet', tasks[0]['target'])
            lock.acquire()
            self.assertIn('andere Modellaktion', s.fail_test('b'))
            lock.release()
            h, sent = handler('/api/ui/action', {'type': 'device.failTest', 'payload': {'id': 'zz'}})
            h.ui_action()
            self.assertEqual(sent[0][1][0]['type'], 'notice')
        with unittest.mock.patch.multiple(s, POOL=FakePool()):
            self.assertIn('Modellkopie trägt', s.fail_test('a'))

    def test_nothing_happens_without_copies_or_during_a_job(self):
        pool = FakePool()
        pool.watch = lambda: (_ for _ in ()).throw(AssertionError('must not be called'))
        with unittest.mock.patch.multiple(s, POOL=pool, POOL_OP_LOCK=s.threading.Lock()):
            s.pool_watch_step()
        busy = s.threading.Lock()
        busy.acquire()
        pool = FakePool('active', {'a': {}})
        pool.watch = lambda: (_ for _ in ()).throw(AssertionError('must not be called'))
        with unittest.mock.patch.multiple(s, POOL=pool, POOL_OP_LOCK=busy):
            s.pool_watch_step()


class RoutingTests(unittest.TestCase):
    MESSAGES = [{'role': 'user', 'content': 'hi'}]

    def serve(self, attempts, stream=False, gone=False, copies=('a', 'b', 'c')):
        """attempts: per try, a function(state) that fills state or raises."""
        pool = FakePool('active', {name: {} for name in copies})
        spread = s.balancer.Balancer()
        spread.configure([{'id': name, 'slots': 1, 'rate': rate} for name, rate in zip(copies, (9.0, 5.0, 1.0))])
        h, sent = handler('/api/chat')
        h.headers = types.SimpleNamespace(get=lambda key, default=None: {'Accept': 'text/event-stream' if stream else 'application/json'}.get(key, default))
        wrote, used = [], []
        h.wfile = types.SimpleNamespace(write=wrote.append, flush=lambda: None)
        h.send_response = lambda code: wrote.append(code)
        h.send_header = lambda *a: None
        h.end_headers = lambda: None
        h.client_gone = lambda: gone
        queue = list(attempts)

        def relay(member, payload, stream_flag, state, deadline):
            used.append(member['id'])
            queue.pop(0)(state)
        h.relay_copy = relay
        log = collections.deque(maxlen=20)
        with unittest.mock.patch.multiple(s, POOL=pool, BALANCER=spread, LLM_REQUESTS=log, CACHE={'cluster': {}}, POOL_QUEUE_SECONDS=0.05):
            h.pool_chat(self.MESSAGES, 64, None)
        return sent, wrote, used, spread.snapshot(), list(log)

    @staticmethod
    def ok(state):
        state.update(complete=True, content='hallo', rate=4.0, tokens=7)

    @staticmethod
    def broken(state):
        raise OSError('connection refused')

    def test_fastest_copy_answers(self):
        sent, _, used, spread, log = self.serve([self.ok])
        self.assertEqual(sent, [(200, {'device_id': 'a', 'model': 'm.gguf', 'content': 'hallo'})])
        self.assertEqual(used, ['a'])
        self.assertEqual((log[0]['route'], log[0]['tokens'], log[0]['tokPerSec'], log[0]['status']), (['a'], 7, 4.0, 'done'))
        self.assertEqual(spread['shares'], {'a': 1})

    def test_a_copy_that_fails_before_the_first_token_is_replaced_unnoticed(self):
        sent, _, used, spread, log = self.serve([self.broken, self.ok])
        self.assertEqual((sent[0][0], sent[0][1]['device_id'], used), (200, 'b', ['a', 'b']))
        state = {c['id']: c for c in spread['copies']}
        self.assertEqual((state['a']['healthy'], state['a']['failed'], state['b']['served']), (False, 1, 1))
        self.assertEqual(len(log), 1)

    def test_gives_up_after_three_copies(self):
        sent, _, used, _, log = self.serve([self.broken, self.broken, self.broken])
        self.assertEqual((sent, used, log[0]['status']), ([(502, {'error': 'upstream_error'})], ['a', 'b', 'c'], 'error'))

    def test_timeout_is_reported_as_timeout(self):
        def slow(state):
            raise TimeoutError()
        sent, _, used, _, _ = self.serve([slow], copies=('a',))
        self.assertEqual(sent, [(504, {'error': 'upstream_timeout'})])

    def test_no_retry_once_tokens_reached_the_client(self):
        def half(state):
            state.update(sent=True, produced=3)
            raise OSError('cut')
        sent, wrote, used, _, log = self.serve([half, self.ok], stream=True)
        self.assertEqual((used, sent), (['a'], []))
        self.assertEqual(wrote[-1], b'data: {"error":"upstream_error"}\n\n')
        self.assertEqual((log[0]['status'], log[0]['tokens']), ('error', 3))

    def test_no_retry_when_the_client_left(self):
        sent, wrote, used, _, _ = self.serve([self.broken, self.ok], gone=True)
        self.assertEqual(used, ['a'])

        def left(state):
            raise s.ClientGone()
        sent, wrote, used, _, log = self.serve([left, self.ok])
        self.assertEqual((used, sent, wrote, log[0]['status']), (['a'], [], [], 'stopped'))

    def test_a_connection_cut_on_the_phone_side_is_retried_not_taken_for_a_client_that_left(self):
        import http.client

        def cut(state):
            # what a closed upstream socket raises while waiting for the answer; a ConnectionResetError subclass
            raise http.client.RemoteDisconnected('Remote end closed connection without response')
        sent, _, used, _, log = self.serve([cut, self.ok])
        self.assertEqual((sent[0][0], sent[0][1]['device_id'], used, log[0]['status']), (200, 'b', ['a', 'b'], 'done'))

    def test_stream_ends_with_done_and_sends_headers_even_for_an_empty_answer(self):
        def empty(state):
            state.update(complete=True, rate=None, tokens=None)
        sent, wrote, _, _, _ = self.serve([empty], stream=True)
        self.assertEqual((sent, wrote), ([], [200, b'data: {"done":true}\n\n']))

    def test_all_copies_unhealthy_answers_at_once(self):
        pool = FakePool('active', {'a': {}})
        spread = s.balancer.Balancer()
        spread.configure([{'id': 'a', 'slots': 1}])
        spread.mark('a', healthy=False)
        h, sent = handler('/api/chat')
        h.headers = types.SimpleNamespace(get=lambda key, default=None: default)
        with unittest.mock.patch.multiple(s, POOL=pool, BALANCER=spread, LLM_REQUESTS=collections.deque(maxlen=20)):
            h.pool_chat(self.MESSAGES, 64, None)
            self.assertEqual(sent, [(503, {'error': 'pool_no_backend'})])
            self.assertEqual(len(s.LLM_REQUESTS), 0)

    def test_chat_route_hands_pool_members_to_the_balancer_and_leaves_others_alone(self):
        pool = FakePool('active', {'a': {}})
        seen = []
        body = {'device_id': 'a', 'messages': self.MESSAGES, 'max_tokens': 32, 'temperature': 0.5}
        with unittest.mock.patch.multiple(s, POOL=pool, CHAT=s.threading.BoundedSemaphore(2), CLUSTER_OP_LOCK=s.threading.Lock()):
            h, sent = handler('/api/chat', body)
            h.pool_chat = lambda messages, limit, temperature: seen.append((messages, limit, temperature))
            h.do_POST()
            self.assertEqual(seen, [(self.MESSAGES, 32, 0.5)])
            self.assertFalse(s.CLUSTER_OP_LOCK.locked())
            h, sent = handler('/api/chat', dict(body, device_id='elsewhere'))
            h.pool_chat = lambda *a: seen.append('wrong')
            with unittest.mock.patch.multiple(s, CACHE={'devices': []}, PRIVATE={}, CONTROL=None):
                h.do_POST()
            self.assertEqual((len(seen), sent), (1, [(409, {'error': 'unavailable'})]))


class RelayTests(unittest.TestCase):
    def relay(self, lines, stream=True, body=None):
        raw = io.BytesIO(b''.join(lines) if stream else body)
        upstream = types.SimpleNamespace(readline=raw.readline, read=raw.read, fp=types.SimpleNamespace(raw=types.SimpleNamespace(_sock=None)))
        opened = []

        registered = []

        @contextlib.contextmanager
        def phone_open(request, timeout, deadline=None, connected=None):
            opened.append((request.full_url, json.loads(request.data), timeout))
            connected('socket')
            # registered before a single byte of the answer exists
            registered.append(set(s.POOL_SOCKETS.get('a', ())))
            yield upstream
        h, sent = handler('/api/chat')
        wrote = []
        h.wfile = types.SimpleNamespace(write=wrote.append, flush=lambda: None)
        h.send_response = lambda code: wrote.append(code)
        h.send_header = lambda *a: None
        h.end_headers = lambda: None
        h.connection = None
        state = {'sent': False, 'complete': False, 'rate': None, 'tokens': None, 'produced': 0, 'content': None}
        sockets = {}
        with unittest.mock.patch.multiple(s, phone_open=phone_open, monitor_disconnect=lambda *a: None, POOL_SOCKETS=sockets):
            try:
                h.relay_copy({'id': 'a', 'host': '10.0.0.7', 'port': 8081}, json.dumps({'x': 1}).encode(), stream, state, time.monotonic() + 30)
                error = None
            except Exception as exc:
                error = exc
        self.assertEqual((registered, sockets.get('a')), ([{'socket'}], set()))
        return state, wrote, sent, opened, error

    @staticmethod
    def event(**payload):
        return b'data: ' + json.dumps(payload).encode() + b'\n\n'

    def test_tokens_are_passed_on_and_headers_wait_for_the_first_one(self):
        lines = [self.event(choices=[{'delta': {'role': 'assistant'}}]), self.event(choices=[{'delta': {'content': 'Hal'}}]), self.event(choices=[{'delta': {'content': 'lo'}}]),
                 self.event(choices=[], timings={'predicted_n': 2, 'predicted_per_second': 4.5}), b'data: [DONE]\n\n']
        state, wrote, sent, opened, error = self.relay(lines)
        self.assertIsNone(error)
        self.assertEqual(opened, [('http://10.0.0.7:8081/v1/chat/completions', {'x': 1}, 10)])
        self.assertEqual(wrote, [200, b'data: {"delta": "Hal"}\n\n', b'data: {"delta": "lo"}\n\n'])
        self.assertEqual((state['complete'], state['sent'], state['produced'], state['rate'], state['tokens']), (True, True, 2, 4.5, 2))

    def test_a_client_that_stops_reading_is_reported_as_gone(self):
        raw = io.BytesIO(self.event(choices=[{'delta': {'content': 'a'}}]))
        upstream = types.SimpleNamespace(readline=raw.readline, read=raw.read)

        @contextlib.contextmanager
        def phone_open(request, timeout, deadline=None, connected=None):
            yield upstream
        h, sent = handler('/api/chat')

        def broken(code):
            raise BrokenPipeError()
        h.send_response = broken
        h.connection = None
        state = {'sent': False, 'complete': False, 'rate': None, 'tokens': None, 'produced': 0, 'content': None}
        with unittest.mock.patch.multiple(s, phone_open=phone_open, monitor_disconnect=lambda *a: None, POOL_SOCKETS={}):
            with self.assertRaises(s.ClientGone):
                h.relay_copy({'id': 'a', 'host': '10.0.0.7', 'port': 8081}, b'{}', True, state, time.monotonic() + 30)

    def test_stream_that_ends_early_raises_and_reports_what_was_sent(self):
        state, wrote, _, _, error = self.relay([self.event(choices=[{'delta': {'content': 'a'}}])])
        self.assertIsInstance(error, ValueError)
        self.assertEqual((state['complete'], state['sent'], state['produced']), (False, True, 1))
        state, wrote, _, _, error = self.relay([])
        self.assertIsInstance(error, ValueError)
        self.assertEqual((state['sent'], wrote), (False, []))

    def test_plain_answer(self):
        body = json.dumps({'choices': [{'message': {'content': 'ok'}}], 'timings': {'predicted_n': 1, 'predicted_per_second': 3.0}}).encode()
        state, wrote, sent, _, error = self.relay([], stream=False, body=body)
        self.assertIsNone(error)
        self.assertEqual((state['content'], state['complete'], state['rate'], state['tokens'], wrote, sent), ('ok', True, 3.0, 1, [], []))


class CollectorTests(unittest.TestCase):
    def collect(self, owned):
        identity = {'serial': 'physical', 'model': 'Phone'}
        lease = types.SimpleNamespace(exists=lambda: True, read_text=lambda: json.dumps({'actor': 'dashboard-replicas-own' if owned else 'dashboard-replicas-other', 'token': 'secret', 'uncertain': True, 'reason': 'replica_pool_ownership', 'expires': 1}))
        reg = types.SimpleNamespace(root=Path('state'), lease_path=lambda serial: lease)
        old = {'_identity_hash': hashlib.sha256(b'physical').hexdigest(), '_transport_hash': hashlib.sha256(b'100.64.0.1:35353').hexdigest(), 'last_seen_at': 'old', 'metrics': {k: s.metric() for k in s.METRICS}}
        asked = []

        def adb(transport, *args):
            if args == ('cat', '/proc/stat'): return 'cpu 1 1 1 10 0 0 0 0\n'
            if args == ('cat', '/proc/meminfo'): return 'MemTotal: 1000 kB\nMemAvailable: 600 kB\n'
            if args == ('dumpsys', 'thermalservice'): return 'Thermal Status: 0\n'
            if args == ('dumpsys', 'battery'): return 'level: 82\n'
            raise ValueError()

        def get(url):
            asked.append(url)
            if url.endswith('/status'):
                return {'worker': True, 'apiReady': True, 'coordinator': True, 'replica': False, 'variant': 'v86', 'canCoord': True,
                        'coordinator_cpu_tuning': {'supported': True, 'max_threads': 8, 'default_cpu_threads': 4, 'default_batch_threads': 8, 'default_poll': 100}}
            if ':8080/props' in url: return {'model_alias': '/models/copy.gguf', 'is_sleeping': False}
            raise s.urllib.error.URLError('refused')

        def refuse(*a, **k):
            raise s.urllib.error.URLError('refused')
        def no_proof(*a, **k):
            raise AssertionError('a copy is not the managed coordinator: no runtime proof for it')
        with unittest.mock.patch.multiple(s, REG=reg, POOL=FakePool('active', {'phone': {}}), CONTROL=None, lock=lambda *a, **k: contextlib.nullcontext(), Adb=lambda **k: None, physical_identity=lambda *a: identity,
                                          device_addresses=lambda *a: ['100.64.0.1'], read_device_ports=lambda *a: dict(s.DEFAULT_PORTS), adb_run=adb, getjson=get, phone_open=refuse,
                                          observe_coordinator_runtime=no_proof, process_rss=lambda *a, **k: 1000):
            d, p = s.collect_one(('phone', '100.64.0.1:35353', identity), old, True)
        return d, p, asked

    def test_a_phone_with_one_of_our_copies_stays_observed(self):
        d, p, asked = self.collect(True)
        self.assertEqual((d['state'], d['reservation']['state'], d['connectivity']['llm']), ('online', 'model_reserved', 'online'))
        self.assertEqual(d['metrics']['loaded_model']['value'], 'copy.gguf')
        self.assertEqual((d['_status_info']['variant'], d['_status_info']['tuning'], d['_pooled']), ('v86', {'cpu_threads': 4, 'batch_threads': 4, 'poll': 100}, True))
        self.assertNotIn('_rpc', d)
        # a copy never counts as the cluster's coordinator
        metrics = {k: s.metric() for k in s.METRICS}
        self.assertEqual(s.cluster_snapshot([dict(d, _rpc=[])], {'phone': p}, {})['evidence']['detail'], 'coordinator_unverified')
        self.assertEqual(s.cluster_snapshot([dict(d, _rpc=[], _pooled=False)], {'phone': p}, {})['coordinator_device_id'], 'phone')
        self.assertNotIn('secret', str(d))
        self.assertTrue(p['verified'])

    def test_a_copy_lease_that_is_not_ours_keeps_the_phone_suspended(self):
        d, p, asked = self.collect(False)
        self.assertEqual((d['reservation']['state'], d['connectivity']['adb'], asked), ('uncertain', 'suspended', []))


class CollectorRobustnessTests(unittest.TestCase):
    def test_a_transport_adb_no_longer_knows_marks_that_phone_unknown(self):
        identity = {'serial': 'physical', 'model': 'Phone'}
        reg = types.SimpleNamespace(root=Path('state'), lease_path=lambda serial: types.SimpleNamespace(exists=lambda: False))

        def gone(*a):
            raise s.AdbError("ADB exit 1: adb: device '10.0.0.9:5555' not found")
        with unittest.mock.patch.multiple(s, REG=reg, lock=lambda *a, **k: contextlib.nullcontext(), Adb=lambda **k: None, physical_identity=gone):
            d, p = s.collect_one(('phone', '100.64.0.1:35353', identity), None, True)
        self.assertEqual((d['connectivity']['adb'], d['state'], p['verified']), ('unknown', 'unknown', False))


class SnapshotTests(unittest.TestCase):
    def test_copies_appear_as_one_shared_model_with_real_figures(self):
        metrics = {k: s.metric() for k in s.METRICS}

        def device(name):
            return {'id': name, 'display_name': name, 'state': 'online', 'metrics': metrics, 'reservation': {'state': 'model_reserved'}, 'runtime': {'worker_ready': True}, '_status_info': {}}
        cache = {'schema_version': 1, 'generated_at': 't', 'collector': {'state': 'ok'}, 'devices': [device('a'), device('b'), device('c')], 'model_memory': {}, 'cluster': {'state': 'unknown', 'model': None, 'assignments': []}}
        pool = FakePool('active', {'a': {}, 'b': {}})
        spread = s.balancer.Balancer()
        spread.configure([{'id': 'a', 'slots': 1, 'rate': 5.0}, {'id': 'b', 'slots': 1, 'rate': 2.0}])
        for seconds in (7.5, 12.0):
            name = spread.acquire()
            spread.release(name, seconds=seconds, tokens=30, rate=99.0)
            spread.mark(name, healthy=False)
        state = {'timers': [], 'herdr': {'connected': False, 'latencyMs': 0, 'feed': []}, 'thermal_fired': 0, 'thermal_last': '', 'thermal_hot': set(), 'pair': 0, 'latency': {},
                 'copies': {'m.gguf': {'devices': ['c'], 'rates': {}, 'left': {}}, 'other.gguf': {'devices': ['a', 'c'], 'rates': {}, 'left': {}}}}
        profiles = {'m.gguf': {'id': 'm.gguf', 'size_bytes': 4 * 1024 ** 3, 'layers': 32, 'sha256': 'x'}, 'other.gguf': {'id': 'other.gguf', 'size_bytes': 1024 ** 3, 'layers': 30, 'sha256': 'y'}}
        with unittest.mock.patch.multiple(s, CACHE=cache, PRIVATE={}, PROFILE_CACHE=profiles, LLM_REQUESTS=collections.deque(), UI_NOTICES=collections.deque(), UI_STATE=state, UI_TASKS=collections.deque(),
                                          CONTROL=None, HISTORY={}, POOL=pool, BALANCER=spread):
            out = s.ui_snapshot()
        model = out['models'][0]
        self.assertEqual((model['id'], model['mode'], model['kind'], model['hosts'], model['state'], model['confirmed']), ('m.gguf', 'shared', 'copies', ['a', 'b'], 'active', True))
        self.assertEqual((model['tokPerSec'], model['rateKind'], model['copyRates']), (6.5, 'copies_sum', {'a': 4.0, 'b': 2.5}))
        self.assertIn('2 Kopien', model['meta'])
        self.assertEqual((out['lb']['shares'], out['lb']['queue'], out['lb']['tokensPerSecond']), ({'a': 1, 'b': 1}, 0, 1.0))
        roles = {n['id']: n['roles'] for n in out['nodes']}
        self.assertEqual((roles['a'], roles['c']), (['Modellkopie'], ['bereit']))
        library = {b['id']: b for b in out['llm']['library']}
        self.assertEqual((library['m.gguf']['state'], library['other.gguf']['state']), ('loaded', 'available'))
        self.assertIn('als Kopien auf 2 Handys möglich', library['other.gguf']['fit'])
        self.assertEqual(out['live']['copies']['state'], 'active')
        text = json.dumps(out, allow_nan=False)
        self.assertNotIn('need_bytes', text)

    def test_a_copy_without_a_measurement_shows_no_sum(self):
        pool = FakePool('active', {'a': {}, 'b': {}}).public()
        lb = {'copies': [{'id': 'a', 'tokPerSec': 4.0, 'measured': True}, {'id': 'b', 'tokPerSec': 9.9, 'measured': False}]}
        entry = s.ui_contract.pool_models(pool, [{'id': 'm.gguf', 'size_bytes': 1024 ** 3, 'layers': 30}], lb)[0]
        self.assertNotIn('tokPerSec', entry)
        self.assertEqual(entry['copyRates'], {'a': 4.0})
        self.assertEqual(s.ui_contract.pool_models({'state': 'stopped', 'model_id': 'm.gguf'}, [], None), [])
        self.assertEqual(s.ui_contract.pool_models(None, [], None), [])


if __name__ == '__main__':
    unittest.main()
