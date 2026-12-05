"""Tests for the page-contract additions in server.py (snapshot, console, actions, extras)."""
import collections
import json
import subprocess
import time
import types
import unittest
import unittest.mock

from test_server import s


def handler(path, body=None, origin='http://host', host='host', content_type='application/json'):
    h = s.Handler.__new__(s.Handler)
    raw = json.dumps(body).encode() if body is not None else b''
    headers = types.SimpleNamespace(
        get=lambda key, default=None: {'Origin': origin, 'Host': host, 'Content-Length': str(len(raw))}.get(key, default),
        get_content_type=lambda: content_type)
    h.path = path
    h.headers = headers
    h.rfile = types.SimpleNamespace(read=lambda n: raw[:n])
    h.allowed = lambda: True
    sent = []
    h.reply = lambda status, data: sent.append((status, data))
    return h, sent


class CoreSamplingTests(unittest.TestCase):
    STAT = 'cpu  10 0 10 80 0 0 0 0 0 0\ncpu0 5 0 5 40 0 0 0 0 0 0\ncpu1 5 0 5 40 0 0 0 0 0 0\nintr 1\n'

    def test_ticks_and_rates(self):
        first = s.cpu_core_ticks(self.STAT)
        self.assertEqual(first, [(0, 50, 40), (1, 50, 40)])
        later = s.cpu_core_ticks('cpu  0 0 0 0 0 0 0 0\ncpu0 15 0 5 80 0 0 0 0\ncpu1 5 0 5 40 0 0 0 0\n')
        self.assertEqual(s.cpu_core_rates(first, later), [20.0, 0.0])

    def test_unknown_instead_of_guess(self):
        first = s.cpu_core_ticks(self.STAT)
        self.assertIsNone(s.cpu_core_ticks('cpu  1 2 3 4 5 6 7 8\n'))
        self.assertIsNone(s.cpu_core_ticks('cpu0 1 2 3 4 5 6 7 8\ncpu0 1 2 3 4 5 6 7 8\n'))
        self.assertIsNone(s.cpu_core_rates(None, first))
        self.assertIsNone(s.cpu_core_rates(first, first[:1]))
        self.assertIsNone(s.cpu_core_rates(first, [(0, 40, 40), (1, 50, 40)]))
        self.assertIsNone(s.cpu_core_rates(first, [(0, 60, 39), (1, 50, 40)]))

    def test_final_tokens(self):
        self.assertEqual(s.final_tokens({'timings': {'predicted_n': 12}}), 12)
        for bad in ({}, {'timings': {'predicted_n': True}}, {'timings': {'predicted_n': 0}}, {'timings': None}, None):
            self.assertIsNone(s.final_tokens(bad))


class ConsoleTests(unittest.TestCase):
    def run_with(self, command, targets, adb):
        devices = [{'id': 'a', 'reservation': {'state': 'none'}}, {'id': 'b', 'reservation': {'state': 'busy'}}, {'id': 'c', 'reservation': {'state': 'none'}}]
        private = {'a': {'verified': True, 'transport': '100.64.0.1:5555'}, 'b': {'verified': True, 'transport': '100.64.0.2:5555'}, 'c': {'verified': False, 'transport': None}}
        with unittest.mock.patch.dict(s.CACHE, {'devices': devices}), unittest.mock.patch.object(s, 'PRIVATE', private), unittest.mock.patch.object(s, 'adb_run', adb):
            return s.run_console(command, targets)

    def test_only_fixed_argv_reaches_a_device(self):
        calls = []

        def adb(transport, *args, timeout=3):
            calls.append((transport, args, timeout))
            return 'line1\r\nline2\n'
        out = self.run_with('free -m', ['a', 'b', 'c', 'ghost'], adb)
        self.assertEqual(calls, [('100.64.0.1:5555', ('free', '-m'), 6)])
        by_host = {m.get('host'): m for m in out[:-1]}
        self.assertEqual(by_host['a']['text'], 'line1\nline2')
        self.assertIn('reserviert', by_host['b']['text'])
        self.assertEqual(by_host['c']['text'], 'nicht erreichbar')
        self.assertNotIn('ghost', by_host)
        self.assertEqual(out[-1], {'type': 'shell.output', 'done': True})

    def test_free_text_is_never_executed(self):
        def adb(*a, **k):
            raise AssertionError('must not reach a device')
        for command in ('rm -rf /sdcard', 'uptime; reboot', 'uptime && id', 'free -m /', '', 'UPTIME'):
            out = self.run_with(command, ['a'], adb)
            self.assertEqual(len(out), 2)
            self.assertIn('Nicht ausgeführt', out[0]['text'])
            self.assertTrue(out[-1]['done'])
        out = self.run_with('docker ps', ['a'], adb)
        self.assertEqual(out[0]['text'], 'Kein Dienst eingerichtet.')      # the list of services on the phones, read from their state
        self.assertTrue(out[-1]['done'])
        for argv in s.SHELL_COMMANDS.values():
            self.assertIsInstance(argv, tuple)
            self.assertTrue(all(isinstance(x, str) and not set(x) & set(';|&$`><\n') for x in argv))

    def test_failures_are_reported_per_device(self):
        def slow(*a, **k):
            raise subprocess.TimeoutExpired('adb', 6)
        self.assertIn('keine Antwort', self.run_with('uptime', ['a'], slow)[0]['text'])

        def broken(*a, **k):
            raise subprocess.CalledProcessError(1, 'adb')
        self.assertEqual(self.run_with('uptime', ['a'], broken)[0]['text'], 'Befehl fehlgeschlagen')
        self.assertEqual(self.run_with('uptime', ['a'], lambda *a, **k: '')[0]['text'], '(keine Ausgabe)')
        long = self.run_with('uptime', ['a'], lambda *a, **k: '\n'.join('x' * 200 for _ in range(100)))[0]['text']
        self.assertLessEqual(len(long), 4000)
        self.assertLessEqual(long.count('\n'), 39)


class ActionTests(unittest.TestCase):
    def test_same_origin_json_only(self):
        for kwargs in ({'origin': 'http://evil'}, {'content_type': 'text/plain'}, {'origin': None}):
            h, sent = handler('/api/ui/action', {'type': 'shell.run', 'payload': {}}, **kwargs)
            h.ui_action()
            self.assertEqual(sent, [(403, {'error': 'forbidden'})])

    def test_invalid_requests(self):
        for body in ({}, {'type': 1}, {'type': 'x', 'payload': []}, {'type': 'x', 'extra': 1}, {'type': 'shell.run', 'payload': {'cmd': 1, 'targets': []}},
                     {'type': 'shell.run', 'payload': {'cmd': 'uptime', 'targets': 'a'}}, {'type': 'shell.run', 'payload': {'cmd': 'uptime', 'targets': [1]}},
                     {'type': 'shell.run', 'payload': {'cmd': 'u' * 201, 'targets': []}}):
            h, sent = handler('/api/ui/action', body)
            h.ui_action()
            self.assertEqual(sent, [(400, {'error': 'invalid_request'})], body)

    def test_console_dispatch_normalises_spacing(self):
        h, sent = handler('/api/ui/action', {'type': 'shell.run', 'payload': {'cmd': '  free   -m ', 'targets': ['a']}})
        with unittest.mock.patch.object(s, 'run_console', lambda command, targets: [('ran', command, targets)]):
            h.ui_action()
        self.assertEqual(sent, [(200, [('ran', 'free -m', ['a'])])])

    def test_pending_actions_answer_with_a_notice_and_change_nothing(self):
        with unittest.mock.patch.object(s, 'UI_NOTICES', collections.deque(maxlen=6)):
            for kind in sorted(s.UI_PENDING):
                h, sent = handler('/api/ui/action', {'type': kind, 'payload': {'id': 'x', 'on': True}})
                h.ui_action()
                self.assertEqual(sent, [(200, [{'type': 'notice', 'text': s.UI_PENDING[kind]}])])
            self.assertEqual(len(s.UI_NOTICES), len(s.UI_PENDING))
            self.assertNotIn('lb.setStrategy', s.UI_PENDING)
            self.assertNotIn('model.setMode', s.UI_PENDING)
            h, sent = handler('/api/ui/action', {'type': 'llm.stop'})
            h.ui_action()
            self.assertEqual(sent, [(200, [])])

    def test_post_route_reaches_the_action_handler(self):
        h, sent = handler('/api/ui/action', {'type': 'llm.stop'})
        h.do_POST()
        self.assertEqual(sent, [(200, [])])


class ExtrasTests(unittest.TestCase):
    def test_timers_are_mapped_from_systemd_json(self):
        soon = int((time.time() + 30) * 1e6)
        later = int((time.time() + 3 * 3600 + 120) * 1e6)
        listing = [{'unit': 'phone-fleet-reconnect.timer', 'next': soon}, {'unit': 'phone-preservation.timer', 'next': later},
                   {'unit': 'phone-optimization.timer', 'next': None}, {'unit': 'other.timer', 'next': soon}]
        states = ('Id=phone-fleet-reconnect.timer\nActiveState=active\n\nId=phone-preservation.timer\nActiveState=active\n\n'
                  'Id=phone-optimization.timer\nActiveState=inactive\n\nId=phone-media-ingest.timer\nActiveState=active\n')
        calls = []

        def run(argv, **kwargs):
            calls.append(argv)
            return types.SimpleNamespace(stdout=json.dumps(listing).encode() if argv[2] == 'list-timers' else states.encode())
        with unittest.mock.patch.object(s.subprocess, 'run', run):
            out = {x['id']: x for x in s.read_timers()}
        self.assertEqual(calls[0][:3], ['systemctl', '--user', 'list-timers'])
        self.assertEqual(calls[1][:3] + sorted(calls[1][3:7]), ['systemctl', '--user', 'show'] + sorted(s.TIMER_UNITS))
        self.assertEqual(set(out), set(s.TIMER_UNITS))
        self.assertEqual((out['phone-fleet-reconnect.timer']['on'], out['phone-fleet-reconnect.timer']['nextText']), (True, 'läuft gerade oder gleich'))
        self.assertRegex(out['phone-preservation.timer']['nextText'], r'^in 3 h [012] min$')
        self.assertRegex(out['phone-preservation.timer']['time'], r'^\d\d:\d\d$')
        self.assertEqual((out['phone-optimization.timer']['on'], out['phone-optimization.timer']['time'], out['phone-optimization.timer']['nextText']), (False, '–', None))
        # a timer whose job is running has no next elapse yet: switched on, not paused
        self.assertEqual((out['phone-media-ingest.timer']['on'], out['phone-media-ingest.timer']['nextText']), (True, 'läuft gerade'))
        self.assertRegex(out['phone-media-ingest.timer']['time'], r'^\d\d:\d\d$')
        with unittest.mock.patch.object(s.subprocess, 'run', return_value=types.SimpleNamespace(stdout=b'{}')):
            with self.assertRaises(ValueError):
                s.read_timers()

    def test_herdr_feed_keeps_only_the_project_thread(self):
        messages = [{'thread': 'phone-cluster', 'sender': 'codex', 'recipient': 'jarvis', 'body': 'Hallo\n  Welt', 'created_at': 1796372529},
                    {'thread': 'phone-cluster', 'sender': 'jarvis', 'recipient': 'codex', 'body': 'x' * 400, 'created_at': 1796372530},
                    {'thread': 'phone-cluster', 'sender': 'p', 'recipient': 'codex', 'body': '[herdr-runtime] {"event":"started"}', 'created_at': 1},
                    {'thread': 'other', 'sender': 'a', 'recipient': 'b', 'body': 'nein', 'created_at': 1}, 'junk']
        done = types.SimpleNamespace(returncode=0, stdout=json.dumps({'ok': True, 'result': {'messages': messages}}))
        with unittest.mock.patch.object(s.subprocess, 'run', return_value=done) as run:
            out = s.read_herdr()
        sent = json.loads(run.call_args[1]['input'])
        self.assertEqual((sent['op'], sent['actor']), ('board.snapshot', s.HERDR_ACTOR))
        self.assertTrue(out['connected'])
        self.assertEqual([f['dir'] for f in out['feed']], ['in', 'out'])
        self.assertEqual(out['feed'][0]['text'], 'codex → jarvis: Hallo Welt')
        self.assertLessEqual(len(out['feed'][1]['text']), 180)
        for bad in (types.SimpleNamespace(returncode=1, stdout='{"ok":true,"result":{}}'), types.SimpleNamespace(returncode=0, stdout='{"ok":false}'), types.SimpleNamespace(returncode=0, stdout='nope')):
            with unittest.mock.patch.object(s.subprocess, 'run', return_value=bad):
                with self.assertRaises(ValueError):
                    s.read_herdr()

    def test_thermal_transitions_are_counted_once(self):
        state = {'thermal_fired': 0, 'thermal_last': '', 'thermal_hot': set()}
        with unittest.mock.patch.object(s, 'UI_STATE', state):
            s.track_thermal([{'id': 'a', 'state': 'thermal_hold'}, {'id': 'b', 'state': 'online'}])
            s.track_thermal([{'id': 'a', 'state': 'thermal_hold'}, {'id': 'b', 'state': 'online'}])
            self.assertEqual(state['thermal_fired'], 1)
            s.track_thermal([{'id': 'a', 'state': 'online'}, {'id': 'b', 'state': 'thermal_hold'}])
            s.track_thermal([{'id': 'a', 'state': 'thermal_hold'}, {'id': 'b', 'state': 'thermal_hold'}])
            self.assertEqual(state['thermal_fired'], 3)
            self.assertRegex(state['thermal_last'], r'^\d\d:\d\d:\d\d$')

    def test_history_gaps_stay_gaps(self):
        now = time.time()
        history = {('a', 'cpu_percent'): collections.deque([(now - 3000, 't', 99.0), (now - 120, 't', 10.0), (now - 60, 't', None), (now - 1, 't', 30.0)]),
                   ('a', 'temperature_c'): collections.deque([(now - 60, 't', 31.26)]),
                   ('b', 'cpu_percent'): collections.deque([(now - 1, 't', 50.0)])}
        with unittest.mock.patch.object(s, 'HISTORY', history):
            per_device, total = s.ui_history([{'id': 'a'}, {'id': 'b'}, {'id': 'never'}])
        self.assertEqual(per_device['a'], {'hist': [10.0, 30.0], 'heat': [31.3]})
        self.assertEqual(per_device['b'], {'hist': [50.0], 'heat': []})
        self.assertNotIn('never', per_device)
        self.assertNotIn(('never', 'cpu_percent'), history)
        self.assertEqual(total[-1], 40.0)
        self.assertEqual(len(total), 2)

    def test_links_report_only_verified_transports(self):
        devices = [{'id': 'a', 'state': 'online'}, {'id': 'b', 'state': 'online'}, {'id': 'c', 'state': 'unknown'}]
        private = {'a': {'verified': True, 'transport': '10.0.0.1:5555'}, 'b': {'verified': False, 'transport': '10.0.0.2:5555'}, 'c': {'verified': True, 'transport': '10.0.0.3:5555'}}
        rows = s.link_summary(devices, private)
        self.assertEqual((rows[0]['name'], rows[0]['value'], rows[0]['on']), ('WLAN 5 GHz', '1 Gerät', True))
        self.assertEqual([r['on'] for r in rows[1:]], [False, False, False, False])
        self.assertEqual(s.link_summary([], {})[0]['on'], False)
        self.assertEqual([r['value'] for r in rows[1:4]], ['unbekannt', 'unbekannt', 'unbekannt'])
        devices[0]['_features'] = ['ble', 'nfc', 'wifi_direct']
        devices[1]['_features'] = ['ble']
        devices.append({'id': 'slot', 'state': 'pending', '_features': ['nfc']})
        rows = {r['name']: r for r in s.link_summary(devices, private)}
        self.assertEqual((rows['Wi-Fi Direct']['value'], rows['Bluetooth LE']['value'], rows['NFC']['value']), ('1 von 2 fähig', '2 von 2 fähig', '1 von 2 fähig'))
        self.assertEqual(rows['NFC']['role'], 'nicht eingerichtet')
        ble = {'senders': ['a', 'b', 'c'], 'listeners': ['a'], 'heard': {'b': {'fresh': True}, 'c': {'fresh': False}}}
        row = {r['name']: r for r in s.link_summary(devices, private, ble)}['Bluetooth LE']
        self.assertEqual(row, {'name': 'Bluetooth LE', 'role': 'Lebenszeichen ohne WLAN', 'value': '1 von 3 gehört · 1 hören mit', 'on': True})
        idle = {r['name']: r for r in s.link_summary(devices, private, {'senders': [], 'listeners': [], 'heard': {}})}['Bluetooth LE']
        self.assertEqual((idle['role'], idle['value'], idle['on']), ('nicht eingerichtet', '2 von 2 fähig', False))

    def test_bluetooth_pass_reads_states_and_what_listeners_heard(self):
        devices = [{'id': 'Flip4', 'state': 'online', 'connectivity': {'adb': 'online'}}, {'id': 'Phone06', 'state': 'online', 'connectivity': {'adb': 'online'}},
                   {'id': 'LGV30', 'state': 'unknown', 'connectivity': {'adb': 'unknown'}}, {'id': 'Phone10', 'state': 'pending', 'connectivity': {'adb': 'unknown'}}]
        private = {'Flip4': {'transport': '10.0.0.4:5555'}, 'Phone06': {'transport': '10.0.0.6:5555'}, 'LGV30': {'transport': '10.0.0.9:5555'}}
        files = {('10.0.0.4:5555', 'ble-state.json'): {'service_running': True, 'sending': True, 'listening': True, 'slot_id': '486b'},
                 ('10.0.0.4:5555', 'ble-sightings.json'): {'sightings': [{'id': '4d6e', 'rssi_dbm': -40, 'age_ms': 3000, 'counter_age_ms': 3000},
                                                                         {'id': s.phone_signals.slot_id('LGV30'), 'rssi_dbm': -60, 'age_ms': 8000, 'counter_age_ms': 8000}]}}
        asked = []

        def read(transport, name):
            asked.append((transport, name))
            if transport == '10.0.0.6:5555': raise subprocess.TimeoutExpired('adb', 4)
            return files.get((transport, name))
        with unittest.mock.patch.dict(s.CACHE, {'devices': devices}), unittest.mock.patch.dict(s.PRIVATE, private, clear=True), unittest.mock.patch.dict(s.BLE, {'view': None}):
            view = s.ble_pass(read)
            self.assertIs(s.BLE['view'], view)
        self.assertEqual(sorted(asked), [('10.0.0.4:5555', 'ble-sightings.json'), ('10.0.0.4:5555', 'ble-state.json'), ('10.0.0.6:5555', 'ble-state.json')])
        self.assertEqual((view['senders'], view['listeners']), (['Flip4'], ['Flip4']))
        # The LG does not answer adb, but the Flip4 still hears it: that is what the second path is for.
        self.assertEqual(view['heard'], {'Phone06': {'by': 'Flip4', 'age_s': 3, 'rssi': -40, 'fresh': True}, 'LGV30': {'by': 'Flip4', 'age_s': 8, 'rssi': -60, 'fresh': True}})
        self.assertRegex(view['observed_at'], r'^\d{4}-\d\d-\d\dT')

    def test_agent_file_reader_refuses_what_is_not_a_small_json_object(self):
        def run_with(returncode, stdout):
            return lambda argv, **kw: types.SimpleNamespace(returncode=returncode, stdout=stdout, argv=argv)
        with unittest.mock.patch.object(s.subprocess, 'run', run_with(0, b'{"sending": true}')):
            self.assertEqual(s.read_agent_file('10.0.0.4:5555', 'ble-state.json'), {'sending': True})
        for code, out in ((1, b'{}'), (0, b''), (0, b'[1]'), (0, b'not json'), (0, b'{"a":"' + b'x' * 70000 + b'"}')):
            with unittest.mock.patch.object(s.subprocess, 'run', run_with(code, out)):
                self.assertIsNone(s.read_agent_file('10.0.0.4:5555', 'ble-state.json'))

    def test_radio_features_are_asked_once_and_never_guessed(self):
        listing = 'feature:reqGlEsVersion=0x30002\nfeature:android.hardware.bluetooth_le\nfeature:android.hardware.nfc\nfeature:android.hardware.nfc.hce\nfeature:android.hardware.wifi.direct\n'
        calls = []
        with unittest.mock.patch.object(s, 'FEATURE_CACHE', {}), unittest.mock.patch.object(s, 'safe_adb_run', lambda *a: calls.append(a) or listing):
            self.assertEqual(s.radio_features('t', 'id1'), ['ble', 'nfc', 'wifi_direct'])
            self.assertEqual(s.radio_features('t', 'id1'), ['ble', 'nfc', 'wifi_direct'])
            self.assertEqual(calls, [('t', 'pm', 'list', 'features')])
        for answer in (None, '', 'error: device offline'):
            with unittest.mock.patch.object(s, 'FEATURE_CACHE', {}) as cache, unittest.mock.patch.object(s, 'safe_adb_run', lambda *a: answer):
                self.assertIsNone(s.radio_features('t', 'id2'))
                self.assertEqual(cache, {})
        with unittest.mock.patch.object(s, 'FEATURE_CACHE', {}), unittest.mock.patch.object(s, 'safe_adb_run', lambda *a: 'feature:android.hardware.nfc.hce\nfeature:android.hardware.wifi\n'):
            self.assertEqual(s.radio_features('t', 'id3'), [])


class SnapshotTests(unittest.TestCase):
    def test_page_snapshot_joins_collector_controller_and_extras(self):
        metrics = {k: s.metric() for k in s.METRICS}
        metrics['battery_percent'] = s.metric(7, 'distai:/status', '2026-12-04T08:00:00Z')
        device = {'id': 'phone', 'display_name': 'Phone', 'state': 'online', 'metrics': metrics, 'reservation': {'state': 'none'}, 'runtime': {'worker_ready': True},
                  '_status_info': {'charging': False, 'models': []}, '_core_percent': [1.0, 2.0], '_generation_identity': {'pid': 1}}
        cache = {'schema_version': 1, 'generated_at': 't', 'collector': {'state': 'ok'}, 'devices': [device], 'model_memory': {'usable_bytes': 5}, 'cluster': {'state': 'unknown', 'model': None, 'assignments': []}}
        log = collections.deque([{'time': '09:00:00', 'model': 'M', 'route': ['phone'], 'tokens': 8, 'ms': 2000, 'tokPerSec': 4.0, 'status': 'done', '_mono': time.monotonic()}])
        notices = collections.deque([{'level': 'info', 'text': 'frisch', 'time': 'x', '_mono': time.monotonic()}, {'level': 'info', 'text': 'alt', 'time': 'x', '_mono': time.monotonic() - 91}])
        state = {'timers': [{'id': 'phone-fleet-reconnect.timer', 'on': True, 'time': '09:00', 'title': 't', 'target': 'x', 'nextText': 'n'}], 'herdr': {'connected': True, 'latencyMs': 4, 'feed': []},
                 'thermal_fired': 2, 'thermal_last': '08:00:00', 'thermal_hot': set(), 'pair': 0,
                 'latency': {'phone|b': (3.21, time.monotonic()), 'phone|old': (9.0, time.monotonic() - 2701)}}
        tasks = collections.deque([{'id': 't-1', 'time': '09:00', 'title': 'M laden', 'target': 'phone', 'status': 'ok', 'progress': 100, 'step': '', 'ref': 'm.gguf'}])
        with unittest.mock.patch.multiple(s, CACHE=cache, PRIVATE={'phone': {'verified': True, 'transport': '10.0.0.1:5555'}}, PROFILE_CACHE={'m.gguf': {'id': 'm.gguf', 'size_bytes': 10, 'layers': 2, 'sha256': 'x'}},
                                          LLM_REQUESTS=log, UI_NOTICES=notices, UI_STATE=state, UI_TASKS=tasks, CONTROL=None, HISTORY={}):
            out = s.ui_snapshot()
            h, sent = handler('/api/ui/snapshot')
            h.do_GET()
        self.assertEqual(sent[0][0], 200)
        text = json.dumps(out)
        for private_marker in ('_mono', '_generation_identity', '_status_info', 'transport', '10.0.0.1'):
            self.assertNotIn(private_marker, text)
        node = out['nodes'][0]
        self.assertEqual((node['battery'], node['charging'], node['lowPower'], node['cores']), (7, False, True, [1.0, 2.0]))
        self.assertEqual(out['llm']['requests'], [{'time': '09:00:00', 'model': 'M', 'route': ['phone'], 'tokens': 8, 'ms': 2000, 'tokPerSec': 4.0, 'status': 'done'}])
        self.assertEqual(out['llm']['library'][0]['id'], 'm.gguf')
        self.assertEqual([a['text'] for a in out['alerts']], ['frisch'])
        self.assertEqual((out['lb']['latencyMs'], out['lb']['queue']), (2000, 0))
        self.assertGreater(out['lb']['rps'], 0)
        rules = {r['id']: r for r in out['rules']}
        self.assertEqual((rules['thermal']['fired'], rules['thermal']['lastTime'], rules['failover']['on']), (2, '08:00:00', True))
        self.assertEqual(out['mesh']['rows'][0]['value'], '1 Gerät')
        self.assertEqual(out['mesh']['latency'], {'phone|b': 3.2})
        self.assertEqual(out['tasks'][0]['title'], 'M laden')
        self.assertEqual(out['herdr']['latencyMs'], 4)
        self.assertEqual(out['live']['unavailable'], ['catalog', 'containers', 'discovery', 'heal'])
        self.assertEqual(out['lb']['strategy'], 'least')
        json.dumps(out, allow_nan=False)

    def test_static_routes(self):
        served = {}
        for path, name in (('/', 'index.html'), ('/live.js', 'live.js'), ('/classic', 'classic.html'), ('/classic/', 'classic.html'), ('/app.js', 'app.js')):
            h, sent = handler(path)
            read = []
            h.send_response = lambda code: read.append(code)
            h.send_header = lambda key, value: read.append((key, value))
            h.end_headers = lambda: None
            h.wfile = types.SimpleNamespace(write=lambda b: read.append(b))
            with unittest.mock.patch.object(s.Path, 'read_bytes', lambda self: served.setdefault(self.name, b'x')):
                h.do_GET()
            self.assertEqual(read[0], 200, path)
            self.assertIn(name, served)
            kind = dict(x for x in read if isinstance(x, tuple))['Content-Type']
            self.assertEqual(kind, 'text/javascript; charset=utf-8' if name.endswith('.js') else 'text/html; charset=utf-8')
        h, sent = handler('/live.css')
        h.do_GET()
        self.assertEqual(sent, [(404, {'error': 'not_found'})])


class ModelActionTests(unittest.TestCase):
    PLAN = {'model': {'id': 'm.gguf'}, 'coordinator_device_id': 'head', 'context_tokens': 2048, 'coordinator_tuning': {'cpu_threads': 4},
            'assignments': [{'device_id': 'head', 'role': 'coordinator'}], '_bindings': {'secret': 1}}

    def control(self, state='unconfigured', plan=None):
        return types.SimpleNamespace(data={'state': state, 'plan': plan}, operation_deadline=None, _phase_budget=lambda n: None)

    def core(self, start=None, stop=None):
        runner = types.SimpleNamespace(start=start or (lambda plan: {'state': 'active', 'plan': plan}), stop=stop or (lambda: {'state': 'stopped'}))
        import re
        return types.SimpleNamespace(NAME=re.compile(r'^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}\.gguf$'), Controller=lambda adapter: runner)

    def test_presets_roundtrip_and_reject_incomplete_plans(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'presets.json'
            self.assertEqual(s.load_model_presets(path), {})
            s.remember_model_preset(self.PLAN, path)
            self.assertEqual(s.load_model_presets(path), {'m.gguf': {'coordinator_device_id': 'head', 'device_ids': ['head'], 'context_tokens': 2048, 'coordinator_tuning': {'cpu_threads': 4}}})
            for bad in (None, {}, dict(self.PLAN, assignments=[]), dict(self.PLAN, coordinator_device_id='other'), dict(self.PLAN, context_tokens='2048')):
                s.remember_model_preset(bad, path)
            self.assertEqual(list(s.load_model_presets(path)), ['m.gguf'])
            self.assertNotIn('secret', path.read_text())
            path.write_text('{broken')
            self.assertEqual(s.load_model_presets(path), {})

    # ---- automatic fit ----
    PROFILE = {'id': 'm.gguf', 'size_bytes': 3200, 'layers': 8, 'layer_bytes': [400] * 8, 'other_bytes': 0, 'kv_bytes_per_token_layer': 0}

    def planner(self):
        """Stand-in for the controller: budget = available bytes, same checks as the real planner."""
        def plan(model, head, nodes, ctx, layer_counts=None):
            ordered = [n for n in nodes if n['id'] == head] + sorted((n for n in nodes if n['id'] != head), key=lambda n: n['id'])
            if layer_counts is not None:
                raise AssertionError('the calculator must leave the layer split to the planner')
            room = [n['available_bytes'] // 400 for n in ordered]
            if any(r < 1 for r in room) or sum(room) < model['layers']:
                raise ValueError('insufficient_per_node_memory')
            return {'ok': True}
        core = self.core()
        core.plan = plan
        core.node_budget_bytes = lambda available, coordinator=False: available
        return core

    def node(self, name, free, speed, coord=True):
        return {'id': name, 'eligible': True, 'available_bytes': free, 'rpc': '10.0.0.1:50052', 'speed': speed, 'can_coord': coord}

    def auto(self, nodes, ctx=2048):
        with unittest.mock.patch.multiple(s, CORE=self.planner(), PROFILE_CACHE={'m.gguf': dict(self.PROFILE)}):
            return s.auto_model_request('m.gguf', ctx, nodes=nodes)

    def test_whole_model_goes_to_the_fastest_phone_that_holds_it(self):
        request, basis = self.auto([self.node('slow', 9000, 5.0), self.node('fast', 4000, 20.0), self.node('fastest_small', 1000, 40.0), self.node('worker_only', 9000, 99.0, coord=False)])
        self.assertEqual(request, {'model_id': 'm.gguf', 'coordinator_device_id': 'fast', 'device_ids': ['fast'], 'context_tokens': 2048})
        self.assertEqual((basis['mode'], basis['devices']), ('solo', ['fast']))
        self.assertIsNone(basis['expected_tokens_per_second'])
        self.assertEqual(s.expected_rate(19.56, 4372812000), 4.5)
        for speed, size in ((0.0, 4372812000), (19.56, 105454432), (19.56, 0), (None, 4372812000)):
            self.assertIsNone(s.expected_rate(speed, size))

    def test_too_big_for_one_phone_is_spread_over_the_fewest_fast_phones(self):
        nodes = [self.node('a_slow', 2400, 1.0), self.node('b_fast', 2000, 30.0), self.node('c_mid', 1600, 10.0), self.node('d_tiny', 400, 50.0, coord=False)]
        request, basis = self.auto(nodes)
        # fastest coordinator b_fast (5 layers of room), then the fastest workers until it fits: d_tiny (1), c_mid (4); a_slow is not needed
        self.assertEqual(request, {'model_id': 'm.gguf', 'coordinator_device_id': 'b_fast', 'device_ids': ['b_fast', 'c_mid', 'd_tiny'], 'context_tokens': 2048})
        self.assertEqual((basis['mode'], basis['devices']), ('shared', ['b_fast', 'c_mid', 'd_tiny']))
        self.assertNotIn('layer_counts', basis)

    def test_calculator_reports_why_nothing_fits(self):
        with self.assertRaisesRegex(ValueError, 'insufficient_per_node_memory'):
            self.auto([self.node('a', 800, 9.0), self.node('b', 800, 8.0)])
        with self.assertRaisesRegex(ValueError, 'no_coordinator'):
            self.auto([self.node('a', 9000, 9.0, coord=False)])
        with unittest.mock.patch.multiple(s, CORE=self.planner(), PROFILE_CACHE={}):
            with self.assertRaisesRegex(ValueError, 'model_unknown'):
                s.auto_model_request('m.gguf', nodes=[self.node('a', 9000, 9.0)])

    def test_load_decides_on_a_sample_taken_after_the_click(self):
        state = {'at': 0.0}
        event = s.threading.Event()
        with unittest.mock.patch.multiple(s, DETAIL=state, FORCE_DETAIL=event):
            self.assertFalse(s.wait_for_fresh_sample(timeout=0.6))
            self.assertTrue(event.is_set())
            state['at'] = time.monotonic() - 5
            self.assertFalse(s.wait_for_fresh_sample(timeout=0.6))
            timer = s.threading.Timer(0.3, lambda: state.update(at=time.monotonic()))
            timer.start()
            self.assertTrue(s.wait_for_fresh_sample(timeout=5))
            timer.join()

    def test_ready_nodes_take_only_free_verified_phones_with_their_own_speed(self):
        def dev(name, free, **over):
            base = {'id': name, 'state': 'online', 'reservation': {'state': 'none'}, '_status_info': {'can_coord': True, 'bench': {'gbps': 12.5}}, 'metrics': {'memory_available_bytes': s.metric(free, 'x', 't')}}
            base.update(over)
            return base
        devices = [dev('ok', 9), dev('nobench', 9, _status_info={}), dev('legacy', 9), dev('leased', 9, reservation={'state': 'busy'}), dev('offline', 9, state='unknown'),
                   dev('stale', 9, metrics={'memory_available_bytes': s.metric(9, 'x', 't', stale=True)}), dev('held', 9), dev('elsewhere', 9)]
        private = {d['id']: {'verified': True, 'eligible': True, 'ports': dict(s.DEFAULT_PORTS), 'transport': '10.0.0.5:5555', 'addresses': ['10.0.0.5']} for d in devices}
        private['legacy']['legacy_worker_only'] = True
        private['held']['eligible'] = False
        private['elsewhere']['addresses'] = ['10.9.9.9']
        with unittest.mock.patch.dict(s.CACHE, {'devices': devices}), unittest.mock.patch.object(s, 'PRIVATE', private):
            nodes = {n['id']: n for n in s.ready_nodes()}
        self.assertEqual(sorted(nodes), ['legacy', 'nobench', 'ok'])
        self.assertEqual((nodes['ok']['speed'], nodes['ok']['can_coord'], nodes['ok']['rpc']), (12.5, True, '10.0.0.5:50052'))
        self.assertEqual((nodes['nobench']['speed'], nodes['legacy']['can_coord']), (0.0, False))

    def test_request_keeps_a_measured_tuning_only_for_the_same_single_phone(self):
        chosen = {'model_id': 'm.gguf', 'coordinator_device_id': 'head', 'device_ids': ['head'], 'context_tokens': 2048}
        with unittest.mock.patch.object(s, 'auto_model_request', lambda model_id: (dict(chosen), {})):
            same = {'m.gguf': {'coordinator_device_id': 'head', 'device_ids': ['head'], 'context_tokens': 2048, 'coordinator_tuning': {'cpu_threads': 4}}}
            self.assertEqual(s.model_request('m.gguf', same)['coordinator_tuning'], {'cpu_threads': 4})
            other = {'m.gguf': dict(same['m.gguf'], device_ids=['elsewhere'])}
            self.assertNotIn('coordinator_tuning', s.model_request('m.gguf', other))
            self.assertEqual(s.model_request('m.gguf', {}), chosen)

    def test_bench_values_are_validated(self):
        self.assertEqual(s.device_bench({'gbps': 19.5, 'gflops': 399, 'groups': []}), {'gbps': 19.5, 'gflops': 399.0})
        for bad in (None, {}, {'gbps': 'fast'}, {'gbps': float('nan')}, {'gbps': -1}, {'gbps': True}):
            self.assertIsNone(s.device_bench(bad))

    def test_preconditions_answer_in_words_and_never_take_the_lock(self):
        lock = s.threading.Lock()
        cases = [('load', 'm.gguf', self.control('active', self.PLAN), 'bereits ein Modell'), ('load', 'unknown.gguf', self.control(), 'nicht im Katalog'),
                 ('load', '../etc/passwd', self.control(), 'Unbekanntes Modell'), ('load', None, self.control(), 'Unbekanntes Modell'),
                 ('unload', 'm.gguf', self.control(), 'nicht geladen'), ('unload', 'other.gguf', self.control('active', self.PLAN), 'nicht geladen')]
        for kind, model, control, expected in cases:
            with unittest.mock.patch.multiple(s, CORE=self.core(), CONTROL=control, PROFILE_CACHE={'m.gguf': {}}, CLUSTER_OP_LOCK=lock):
                self.assertIn(expected, s.start_model_job(kind, model))
            self.assertFalse(lock.locked())
        with unittest.mock.patch.multiple(s, CORE=None, CONTROL=None):
            self.assertIn('nicht verfügbar', s.start_model_job('load', 'm.gguf'))
        lock.acquire()
        with unittest.mock.patch.multiple(s, CORE=self.core(), CONTROL=self.control(), PROFILE_CACHE={'m.gguf': {}}, CLUSTER_OP_LOCK=lock):
            self.assertIn('andere Modellaktion', s.start_model_job('load', 'm.gguf'))
        self.assertTrue(lock.locked())

    def run_job(self, kind, core, control, plan=None, raises=None):
        import tempfile
        from pathlib import Path
        lock = s.threading.Lock()
        lock.acquire()
        tasks = collections.deque(maxlen=12)

        def make(req):
            if raises:
                raise raises
            return dict(plan or self.PLAN, requested=req)
        with tempfile.TemporaryDirectory() as tmp:
            with unittest.mock.patch.multiple(s, CORE=core, CONTROL=control, CLUSTER_OP_LOCK=lock, UI_TASKS=tasks, UI_TASK_SEQ=[0], make_cluster_plan=make,
                                              MODEL_PRESETS_PATH=Path(tmp) / 'p.json', auto_model_request=lambda model_id: ({'model_id': model_id, 'coordinator_device_id': 'head', 'device_ids': ['head'], 'context_tokens': 2048}, {}), wait_for_fresh_sample=lambda timeout=None: True):
                task = s.ui_task('M laden', '', 'm.gguf')
                s.model_job(kind, 'm.gguf', task)
                presets = s.load_model_presets()
        return task, lock, control, presets

    def test_load_starts_the_plan_records_the_preset_and_releases_everything(self):
        started = []
        task, lock, control, presets = self.run_job('load', self.core(start=lambda plan: started.append(plan) or {'state': 'active', 'plan': plan}), self.control())
        self.assertEqual((task['status'], task['progress'], task['step'], task['target'], task['id']), ('ok', 100, '', 'head', 't-1'))
        self.assertEqual(started[0]['requested'], {'model_id': 'm.gguf', 'coordinator_device_id': 'head', 'device_ids': ['head'], 'context_tokens': 2048})
        self.assertEqual(presets['m.gguf']['coordinator_tuning'], {'cpu_threads': 4})
        self.assertFalse(lock.locked())
        self.assertIsNone(control.operation_deadline)

    def test_failures_end_as_error_tasks_with_a_reason_and_free_the_lock(self):
        task, lock, control, presets = self.run_job('load', self.core(), self.control(), raises=ValueError('insufficient_per_node_memory'))
        self.assertEqual((task['status'], task['target']), ('error', 'zu wenig freier Arbeitsspeicher'))
        self.assertEqual(presets, {})
        self.assertFalse(lock.locked())

        def boom(plan):
            raise RuntimeError('adb: device offline at 10.0.0.9')
        task, lock, control, presets = self.run_job('load', self.core(start=boom), self.control())
        self.assertEqual(task['status'], 'error')
        self.assertNotIn('10.0.0.9', task['target'])
        self.assertFalse(lock.locked())
        self.assertIsNone(control.operation_deadline)

    def test_load_waits_for_the_collector_after_a_stop_but_not_forever(self):
        import tempfile
        from pathlib import Path
        attempts = []

        def flaky(req):
            attempts.append(req)
            if len(attempts) < 3:
                raise ValueError('device_unavailable')
            return dict(self.PLAN)

        def run(make, core=None):
            lock = s.threading.Lock()
            lock.acquire()
            with tempfile.TemporaryDirectory() as tmp:
                with unittest.mock.patch.multiple(s, CORE=core or self.core(), CONTROL=self.control(), CLUSTER_OP_LOCK=lock, UI_TASKS=collections.deque(maxlen=12), UI_TASK_SEQ=[0],
                                                  make_cluster_plan=make, MODEL_PRESETS_PATH=Path(tmp) / 'p.json', auto_model_request=lambda model_id: ({'model_id': model_id, 'coordinator_device_id': 'head', 'device_ids': ['head'], 'context_tokens': 2048}, {}), wait_for_fresh_sample=lambda timeout=None: True, MODEL_READY_WAIT_SECONDS=0):
                    task = s.ui_task('M laden', '', 'm.gguf')
                    s.model_job('load', 'm.gguf', task)
            return task, lock
        task, lock = run(flaky)
        self.assertEqual((task['status'], len(attempts)), ('ok', 3))
        self.assertFalse(lock.locked())
        never = []

        def unavailable(req):
            never.append(1)
            raise ValueError('device_unavailable')
        task, lock = run(unavailable)
        self.assertEqual((task['status'], task['target'], len(never)), ('error', 'Gerät nicht bereit', s.MODEL_READY_ATTEMPTS))
        self.assertFalse(lock.locked())
        once = []

        def too_big(req):
            once.append(1)
            raise ValueError('insufficient_per_node_memory')
        task, lock = run(too_big)
        self.assertEqual((task['status'], len(once)), ('error', 1))

    def test_unload_stops_the_runtime(self):
        stopped = []
        task, lock, control, presets = self.run_job('unload', self.core(stop=lambda: stopped.append(1) or {'state': 'stopped'}), self.control('active', self.PLAN))
        self.assertEqual((stopped, task['status']), ([1], 'ok'))
        self.assertFalse(lock.locked())

        def stuck():
            raise RuntimeError('x')
        task, lock, control, presets = self.run_job('unload', self.core(stop=stuck), self.control('active', self.PLAN))
        self.assertEqual((task['status'], task['target']), ('error', 'Stopp nicht bestätigt'))

    def test_action_route_starts_jobs_or_explains(self):
        with unittest.mock.patch.object(s, 'start_model_job', lambda kind, model: None if (kind, model) == ('load', 'm.gguf') else 'Grund'), unittest.mock.patch.object(s, 'UI_NOTICES', collections.deque(maxlen=6)):
            h, sent = handler('/api/ui/action', {'type': 'model.load', 'payload': {'id': 'm.gguf'}})
            h.ui_action()
            self.assertEqual(sent, [(200, [])])
            h, sent = handler('/api/ui/action', {'type': 'model.unload', 'payload': {'id': 'm.gguf'}})
            h.ui_action()
            self.assertEqual(sent, [(200, [{'type': 'notice', 'text': 'Grund'}])])
            self.assertEqual(s.UI_NOTICES[0]['level'], 'warn')


class HerdrSendTests(unittest.TestCase):
    def send(self, text, response='{"ok":true,"result":{"ids":["m-1"]}}', code=0):
        calls = []

        def run(argv, **kwargs):
            calls.append(json.loads(kwargs['input']))
            return types.SimpleNamespace(returncode=code, stdout=response)
        state = {'herdr': {'connected': True, 'latencyMs': 1, 'feed': [{'dir': 'in', 'text': 'alt', 'time': 'x'}] * 5}}
        with unittest.mock.patch.object(s.subprocess, 'run', run), unittest.mock.patch.object(s, 'UI_STATE', state):
            problem = s.herdr_send(text)
        return problem, calls, state

    def test_plain_text_informs_the_other_members_without_waking_them(self):
        problem, calls, state = self.send('  Hallo   Herde ')
        self.assertIsNone(problem)
        args = calls[0]['args']
        self.assertEqual((calls[0]['op'], calls[0]['actor'], args['kind'], args['thread']), ('message.send', s.HERDR_ACTOR, 'status', 'phone-cluster'))
        self.assertEqual(sorted(args['to']), sorted(x for x in s.HERDR_PEERS if x != s.HERDR_ACTOR))
        self.assertEqual(args['body'], '[Betreiber · Phone-Dashboard] Hallo Herde')
        self.assertEqual((len(state['herdr']['feed']), state['herdr']['feed'][0]['dir']), (5, 'out'))

    def test_mention_asks_exactly_one_member(self):
        problem, calls, state = self.send('@claude bitte prüfen')
        self.assertIsNone(problem)
        self.assertEqual((calls[0]['args']['to'], calls[0]['args']['kind'], calls[0]['args']['body']), (['claude-desktop'], 'request', '[Betreiber · Phone-Dashboard] bitte prüfen'))
        for bad in ('@niemand hallo', '@' + s.HERDR_ACTOR + ' selbst'):
            problem, calls, state = self.send(bad)
            self.assertIn('Unbekannter Empfänger', problem)
            self.assertEqual(calls, [])

    def test_invalid_and_failed_sends_are_reported(self):
        for text in ('', '   ', 'x' * 1001):
            problem, calls, state = self.send(text)
            self.assertIn('leer oder zu lang', problem)
            self.assertEqual(calls, [])
        self.assertIn('abgelehnt', self.send('hallo', '{"ok":false,"error":"x"}')[0])
        self.assertIn('abgelehnt', self.send('hallo', code=1)[0])
        self.assertIn('nicht geantwortet', self.send('hallo', 'kein json')[0])


class OperatorSettingTests(unittest.TestCase):
    def settings(self, **over):
        base = {'battery': True, 'radioAwake': True, 'screenOn': True, 'deepThink': False, 'quickRoute': False, 'solo': [], 'strategy': 'least'}
        base.update(over)
        return base

    def test_battery_hold_needs_low_level_and_no_charger(self):
        with unittest.mock.patch.object(s, 'UI_SETTINGS', self.settings()):
            self.assertEqual(s.eligibility_holds('p', {'battery': 19, 'charging': False}), ['battery'])
            for status in ({'battery': 19, 'charging': True}, {'battery': 20, 'charging': False}, {'battery': 19}, {'battery': -1, 'charging': False},
                           {'battery': '5', 'charging': False}, {}, None):
                self.assertEqual(s.eligibility_holds('p', status), [], status)
        with unittest.mock.patch.object(s, 'UI_SETTINGS', self.settings(battery=False, solo=['p'])):
            self.assertEqual(s.eligibility_holds('p', {'battery': 5, 'charging': False}), ['solo'])
            self.assertEqual(s.eligibility_holds('q', {'battery': 5, 'charging': False}), [])

    def test_collector_takes_held_phones_out_of_new_plans(self):
        import contextlib
        import hashlib
        from pathlib import Path
        identity = {'serial': 'physical', 'model': 'Phone'}
        transport = '100.64.0.1:35353'
        reg = types.SimpleNamespace(root=Path('state'), lease_path=lambda serial: types.SimpleNamespace(exists=lambda: False))
        metrics = {k: s.metric() for k in s.METRICS}
        metrics['thermal_status'] = s.metric(0, 'adb:dumpsys thermalservice', 'old')
        old = {'_identity_hash': hashlib.sha256(b'physical').hexdigest(), '_transport_hash': hashlib.sha256(transport.encode()).hexdigest(), '_verified_at': time.time(),
               '_ports': dict(s.DEFAULT_PORTS), '_addresses': ['100.64.0.1'], 'last_seen_at': 'old', 'connectivity': {'adb': 'online', 'distai': 'online', 'llm': 'offline'}, 'metrics': metrics}

        def run(status, settings):
            def get(url):
                if url.endswith('/status'):
                    return dict({'worker': True, 'coordinator': False}, **status)
                raise OSError('no model loaded')
            with unittest.mock.patch.multiple(s, REG=reg, CONTROL=None, lock=lambda *a, **k: contextlib.nullcontext(), getjson=get, safe_adb_run=lambda *a: None, UI_SETTINGS=settings,
                                              physical_identity=lambda *a: self.fail('basic tick must not detail-probe')):
                return s.collect_one(('phone', transport, identity), old, False)
        d, private = run({'battery': 10, 'charging': False}, self.settings())
        self.assertEqual((private['eligible'], private['eligibility_known'], d['_holds']), (False, True, ['battery']))
        d, private = run({'battery': 10, 'charging': True}, self.settings())
        self.assertTrue(private['eligible'])
        self.assertNotIn('_holds', d)
        d, private = run({'battery': 10, 'charging': False}, self.settings(battery=False))
        self.assertTrue(private['eligible'])
        d, private = run({'battery': 90, 'charging': True}, self.settings(solo=['phone']))
        self.assertEqual((private['eligible'], d['_holds']), (False, ['solo']))

    def test_settings_roundtrip_ignores_junk(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'settings.json'
            state = self.settings(battery=False, screenOn=False, deepThink=True, quickRoute=True, solo=['b', 'a'], strategy='eco')
            spread = s.balancer.Balancer()
            with unittest.mock.patch.object(s, 'UI_SETTINGS', state):
                self.assertTrue(s.save_ui_settings(path))
            fresh = self.settings()
            with unittest.mock.patch.object(s, 'UI_SETTINGS', fresh), unittest.mock.patch.object(s, 'BALANCER', spread):
                s.load_ui_settings(path)
            self.assertEqual(fresh, self.settings(battery=False, screenOn=False, deepThink=True, quickRoute=True, solo=['a', 'b'], strategy='eco'))
            self.assertEqual(spread.strategy, 'eco')
            path.write_text('{"battery":"no","radioAwake":0,"solo":[1,"ok",{"x":1}],"other":1,"strategy":"random"}')
            fresh = self.settings()
            with unittest.mock.patch.object(s, 'UI_SETTINGS', fresh), unittest.mock.patch.object(s, 'BALANCER', spread):
                s.load_ui_settings(path)
                s.load_ui_settings(Path(tmp) / 'missing.json')
            self.assertEqual(fresh, self.settings(solo=['ok']))
            self.assertEqual(spread.strategy, 'eco')

    def test_chat_body_switches_thinking_off_unless_asked(self):
        messages = [{'role': 'user', 'content': 'x'}]
        self.assertEqual(s.chat_body('m.gguf', messages, 128, False, None, False),
                         {'model': 'm.gguf', 'messages': messages, 'max_tokens': 128, 'stream': False, 'chat_template_kwargs': {'enable_thinking': False}})
        self.assertEqual(s.chat_body('m.gguf', messages, 512, True, 0.2, True), {'model': 'm.gguf', 'messages': messages, 'max_tokens': 512, 'stream': True, 'temperature': 0.2})

    def test_quick_route_sends_simple_questions_to_the_smaller_model(self):
        pool = types.SimpleNamespace(data={'state': 'active', 'model': {'id': 'small.gguf', 'size_bytes': 100}, 'members': {'c1': {}, 'c2': {}}}, ready=lambda: [{'id': 'c1'}, {'id': 'c2'}])
        control = types.SimpleNamespace(data={'state': 'active', 'plan': {'coordinator_device_id': 'head', 'model': {'id': 'large.gguf', 'size_bytes': 1000}}})
        easy = [{'role': 'user', 'content': 'Hallo'}]
        hard = [{'role': 'user', 'content': 'Warum ist der Himmel blau?'}]
        count = {'fired': 0, 'last': ''}
        with unittest.mock.patch.multiple(s, POOL=pool, CONTROL=control, UI_SETTINGS=self.settings(quickRoute=True), QUICK_ROUTE=count):
            self.assertEqual(s.quick_route_target('head', easy), ('c1', {'kind': 'simple', 'reason': 'short_plain', 'model': 'small.gguf'}))
            self.assertEqual(s.quick_route_target('c2', easy)[0], 'c2')            # already at a copy
            self.assertEqual(s.quick_route_target('c2', hard), ('head', {'kind': 'hard', 'reason': 'task_word', 'model': 'large.gguf'}))
            self.assertEqual(s.quick_route_target('head', hard)[0], 'head')
            self.assertEqual((count['fired'], bool(count['last'])), (2, True))        # counted only when a request was moved
            self.assertEqual(s.quick_route_target('head', easy, 'fixed'), ('head', None))
            self.assertEqual(s.quick_route_target('other', easy), ('other', None))  # addressed to a phone outside both
        with unittest.mock.patch.multiple(s, POOL=pool, CONTROL=control, UI_SETTINGS=self.settings(), QUICK_ROUTE=count):
            self.assertEqual(s.quick_route_target('head', easy), ('head', None))    # rule off
            self.assertEqual(s.quick_route_target('head', easy, 'auto')[0], 'c1')   # asked for in the request
        control.data['plan']['model']['size_bytes'] = 150                         # same class of model: nothing moves
        with unittest.mock.patch.multiple(s, POOL=pool, CONTROL=control, UI_SETTINGS=self.settings(quickRoute=True), QUICK_ROUTE=count):
            self.assertEqual(s.quick_route_target('head', easy), ('head', None))
            control.data['plan']['model']['size_bytes'] = 1000; pool.ready = lambda: []
            self.assertEqual(s.quick_route_target('head', easy), ('head', None))    # no copy is ready
            pool.ready = lambda: [{'id': 'c1'}]; control.data['state'] = 'failed'
            self.assertEqual(s.quick_route_target('c1', hard), ('c1', None))        # nothing is split
        with unittest.mock.patch.multiple(s, POOL=None, CONTROL=control, UI_SETTINGS=self.settings(quickRoute=True)):
            self.assertEqual(s.quick_route_target('head', easy), ('head', None))

    def test_rules_switch_what_they_name(self):
        state = self.settings()
        timers = []
        with unittest.mock.patch.multiple(s, UI_SETTINGS=state, save_ui_settings=lambda path=None: True, set_timer=lambda unit, on: timers.append((unit, on))):
            self.assertIsNone(s.set_rule('battery', False))
            self.assertIsNone(s.set_rule('radioAwake', False))
            self.assertIsNone(s.set_rule('screenOn', False))
            self.assertIsNone(s.set_rule('deepThink', True))
            self.assertTrue(state['deepThink'])
            self.assertIsNone(s.set_rule('quickRoute', True))
            self.assertTrue(state['quickRoute'])
            self.assertEqual((state['battery'], state['radioAwake'], state['screenOn']), (False, False, False))
            self.assertIn('nicht abschalten', s.set_rule('thermal', False))
            s.set_rule('failover', False)
            self.assertEqual(timers, [('phone-fleet-reconnect.timer', False)])
            self.assertIn('gibt es', s.set_rule('autoJoin', True))
            self.assertIn('Ungültig', s.set_rule('battery', 'off'))
        with unittest.mock.patch.multiple(s, UI_SETTINGS=self.settings(), save_ui_settings=lambda path=None: False):
            self.assertIn('nicht gespeichert', s.set_rule('battery', False))

    def test_timer_switch_only_touches_known_units(self):
        calls = []

        def run(argv, **kwargs):
            calls.append(argv)
            return types.SimpleNamespace(stdout=b'[]')
        with unittest.mock.patch.object(s.subprocess, 'run', run), unittest.mock.patch.object(s, 'UI_STATE', {'timers': []}):
            self.assertIn('Unbekannter', s.set_timer('ssh.service', False))
            self.assertIn('Unbekannter', s.set_timer('phone-preservation.timer; reboot', False))
            self.assertEqual(calls, [])
            self.assertIsNone(s.set_timer('phone-preservation.timer', False))
            self.assertEqual(calls[0], ['systemctl', '--user', 'stop', 'phone-preservation.timer'])
            self.assertIsNone(s.set_timer('phone-preservation.timer', True))
            self.assertIn(['systemctl', '--user', 'start', 'phone-preservation.timer'], calls)
            self.assertEqual([c[2] for c in calls if c[2] in ('start', 'stop')], ['stop', 'start'])

        def fail(argv, **kwargs):
            raise subprocess.CalledProcessError(1, argv)
        with unittest.mock.patch.object(s.subprocess, 'run', fail):
            self.assertIn('nicht umschalten', s.set_timer('phone-preservation.timer', False))

    def test_device_mode_is_stored_and_explains_a_carried_model(self):
        state = self.settings()
        cache = {'devices': [{'id': 'a', 'state': 'online'}, {'id': 'head', 'state': 'online'}, {'id': 'slot', 'state': 'pending'}], 'cluster': {'assignments': [{'device_id': 'head'}]}}
        with unittest.mock.patch.dict(s.CACHE, cache), unittest.mock.patch.multiple(s, UI_SETTINGS=state, save_ui_settings=lambda path=None: True):
            self.assertIsNone(s.set_device_mode('a', 'solo'))
            self.assertIn('ab dem nächsten Laden', s.set_device_mode('head', 'solo'))
            self.assertEqual(state['solo'], ['a', 'head'])
            self.assertIsNone(s.set_device_mode('a', 'shared'))
            self.assertEqual(state['solo'], ['head'])
            for name, mode in (('ghost', 'solo'), ('slot', 'solo'), ('a', 'both')):
                self.assertIn('Unbekannt', s.set_device_mode(name, mode))

    def test_battery_transitions_are_counted_once(self):
        state = {'held': set(), 'fired': 0, 'last': ''}
        with unittest.mock.patch.object(s, 'BATTERY', state):
            s.track_battery([{'id': 'a', '_holds': ['battery']}, {'id': 'b', '_holds': ['solo']}, {'id': 'c'}])
            s.track_battery([{'id': 'a', '_holds': ['battery']}])
            self.assertEqual(state['fired'], 1)
            s.track_battery([{'id': 'a'}])
            s.track_battery([{'id': 'a', '_holds': ['battery']}])
            self.assertEqual(state['fired'], 2)

    def test_action_route(self):
        seen = []
        with unittest.mock.patch.multiple(s, set_rule=lambda r, on: seen.append(('rule', r, on)), set_timer=lambda u, on: seen.append(('timer', u, on)),
                                          set_device_mode=lambda n, m: seen.append(('mode', n, m)) or 'Hinweis', UI_NOTICES=collections.deque(maxlen=6)):
            for body in ({'type': 'rule.toggle', 'payload': {'id': 'battery', 'on': False}}, {'type': 'schedule.toggle', 'payload': {'id': 'phone-preservation.timer', 'on': True}}):
                h, sent = handler('/api/ui/action', body)
                h.ui_action()
                self.assertEqual(sent, [(200, [])])
            h, sent = handler('/api/ui/action', {'type': 'device.setMode', 'payload': {'id': 'a', 'mode': 'solo'}})
            h.ui_action()
            self.assertEqual(sent, [(200, [{'type': 'notice', 'text': 'Hinweis'}])])
            h, sent = handler('/api/ui/action', {'type': 'schedule.toggle', 'payload': {'id': 'phone-preservation.timer', 'on': 'yes'}})
            h.ui_action()
            self.assertEqual(sent[0][1][0]['text'], 'Ungültiger Schaltzustand.')
            h, sent = handler('/api/ui/action', {'type': 'rule.toggle', 'payload': {'on': True}})
            h.ui_action()
            self.assertEqual(sent, [(400, {'error': 'invalid_request'})])
        self.assertEqual(seen, [('rule', 'battery', False), ('timer', 'phone-preservation.timer', True), ('mode', 'a', 'solo')])


class FrontRuleTests(unittest.TestCase):
    DARK = {'awake': False, 'app_in_front': False}
    skip = ()

    def test_phones_on_the_exception_list_are_left_alone(self):
        self.skip = ('b',)
        keeper, saved = self.keeper(), []
        a, b, c = self.patched(keeper, True, saved)
        with a, b, c:
            s.front_pass()
            self.assertEqual(s.front_before_start(None), 1)
        self.assertEqual(self.brought, ['c:5555'])

    def test_exception_list_file(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'skip.json'
            self.assertEqual(s.front_skip(path), set())
            path.write_text('["Phone08", "Blackview", 5, null]')
            self.assertEqual(s.front_skip(path), {'Phone08', 'Blackview'})
            for junk in ('{"a":1}', 'x', '[' + '"a",' * 5000 + '"b"]'):
                path.write_text(junk)
                self.assertEqual(s.front_skip(path), set())
            # without an explicit file both lists count: the rule's exceptions and the never-wake list
            path.write_text('["Phone08"]')
            never = Path(tmp) / 'never.json'
            never.write_text('["Pixel9Pro"]')
            with unittest.mock.patch.multiple(s, FRONT_SKIP_PATH=path, NEVER_WAKE_PATH=never):
                self.assertEqual(s.front_skip(), {'Phone08', 'Pixel9Pro'})
            with unittest.mock.patch.multiple(s, FRONT_SKIP_PATH=Path(tmp) / 'gone.json', NEVER_WAKE_PATH=never):
                self.assertEqual(s.front_skip(), {'Pixel9Pro'})

    def keeper(self):
        self.brought, self.put_back = [], []
        return s.front_keeper.FrontKeeper(bring=lambda t: self.brought.append(t) or True, read=lambda t: {'stay': '0', 'mode': '1', 'level': '90'},
                                          put_back=lambda t, old: self.put_back.append((t, old)) or True, clock=lambda: 1000.0)

    def devices(self):
        on = {'adb': 'online', 'distai': 'online'}
        return [{'id': 'a', 'state': 'online', 'connectivity': on, '_front': {'awake': True, 'app_in_front': True}},
                {'id': 'b', 'state': 'online', 'connectivity': on, '_front': dict(self.DARK)},
                {'id': 'c', 'state': 'online', 'connectivity': on},                                   # not read yet
                {'id': 'd', 'state': 'online', 'connectivity': {'adb': 'online', 'distai': 'offline'}, '_front': dict(self.DARK)},
                {'id': 'e', 'state': 'online', 'connectivity': on, '_front': dict(self.DARK), 'reservation': {'state': 'busy'}},
                {'id': 'slot', 'state': 'pending', 'connectivity': on, '_front': dict(self.DARK)}]

    def patched(self, keeper, screen_on, saved):
        private = {k: {'transport': k + ':5555'} for k in 'abcde'}
        return (unittest.mock.patch.dict(s.CACHE, {'devices': self.devices()}), unittest.mock.patch.dict(s.PRIVATE, private, clear=True),
                unittest.mock.patch.multiple(s, FRONT_KEEPER=keeper, UI_SETTINGS={'screenOn': screen_on}, save_front_old=lambda path=None: saved.append(1) or True, FRONT_SETTLE_SECONDS=0,
                                             front_skip=lambda path=None: set(self.skip)))

    def test_pass_brings_only_dark_phones_that_run_the_app(self):
        keeper, saved = self.keeper(), []
        a, b, c = self.patched(keeper, True, saved)
        with a, b, c:
            s.front_pass()
            s.front_pass()
        self.assertEqual(self.brought, ['b:5555'])
        self.assertEqual(saved, [1])
        self.assertEqual(keeper.old, {'b': {'stay': '0', 'mode': '1', 'level': '90'}})

    def test_switching_the_rule_off_puts_the_settings_back(self):
        keeper, saved = self.keeper(), []
        a, b, c = self.patched(keeper, True, saved)
        with a, b, c:
            s.front_pass()
        a, b, c = self.patched(keeper, False, saved)
        with a, b, c:
            s.front_pass()
            s.front_pass()
        self.assertEqual(self.put_back, [('b:5555', {'stay': '0', 'mode': '1', 'level': '90'})])
        self.assertEqual((keeper.old, saved), ({}, [1, 1]))

    def test_before_a_model_start_every_candidate_comes_to_the_front(self):
        keeper, saved = self.keeper(), []
        a, b, c = self.patched(keeper, True, saved)
        task = {}
        with a, b, c, unittest.mock.patch.object(s, 'ui_task_update', lambda t, **kw: t.update(kw)):
            s.FORCE_DETAIL.clear()
            self.assertEqual(s.front_before_start(task), 2)
            self.assertTrue(s.FORCE_DETAIL.is_set()); s.FORCE_DETAIL.clear()
        # b is dark, c has not been read yet; a is in front, d does not run the app, e is held by another job
        self.assertEqual(sorted(self.brought), ['b:5555', 'c:5555'])
        self.assertIn('nach vorn', task['step'])
        keeper, saved = self.keeper(), []
        a, b, c = self.patched(keeper, False, saved)
        with a, b, c:
            self.assertEqual(s.front_before_start(None), 0)
        self.assertEqual(self.brought, [])

    def test_old_settings_file_roundtrip_ignores_junk(self):
        import tempfile
        from pathlib import Path
        keeper = self.keeper()
        with tempfile.TemporaryDirectory() as tmp, unittest.mock.patch.object(s, 'FRONT_KEEPER', keeper):
            path = Path(tmp) / 'front.json'
            keeper.old.update({'b': {'stay': '0', 'level': '90'}})
            self.assertTrue(s.save_front_old(path))
            keeper.old.clear()
            s.load_front_old(path)
            self.assertEqual(keeper.old, {'b': {'stay': '0', 'level': '90'}})
            keeper.old.clear()
            path.write_text('{"b":{"stay":"0; reboot","level":"7","other":"1"},"c":"x","d":{"mode":1}}')
            s.load_front_old(path)
            s.load_front_old(Path(tmp) / 'missing.json')
            self.assertEqual(keeper.old, {'b': {'level': '7'}, 'd': {}})

    def test_reading_goes_into_the_device(self):
        self.assertEqual(s.front_keeper.parse_front('mWakefulness=Awake\n mCurrentFocus=Window{1 u0 com.distai.app/x.Main}\n'), {'awake': True, 'app_in_front': True})
        self.assertIn('mCurrentFocus', s.front_keeper.READ_COMMAND)


class KeepaliveTests(unittest.TestCase):
    class Proc:
        def __init__(self, argv):
            self.argv = argv
            self.ended = None
            self.terminated = False

        def poll(self):
            return self.ended

        def terminate(self):
            self.terminated = True
            self.ended = -15

    def setUp(self):
        self.spawned = []
        self.state = {'procs': {}, 'seen': None, 'fired': 0, 'last': ''}
        self.lock = s.threading.Lock()
        self.cluster = {'state': 'active', 'coordinator_device_id': 'head', 'assignments': [{'device_id': 'head'}, {'device_id': 'w1'}, {'device_id': 'w2'}]}
        self.devices = [{'id': 'head', '_processing': {'value': 0}}, {'id': 'w1'}, {'id': 'w2'}]
        self.private = {'head': {'verified': True, 'transport': '192.168.1.2:5555'}, 'w1': {'verified': True, 'transport': '192.168.1.3:5555'},
                        'w2': {'verified': False, 'transport': '192.168.1.4:5555'}, 'other': {'verified': True, 'transport': '192.168.1.9:5555'}}

    def step(self, now):
        def popen(argv, **kwargs):
            proc = self.Proc(argv)
            self.spawned.append(proc)
            return proc
        with unittest.mock.patch.dict(s.CACHE, {'cluster': self.cluster, 'devices': self.devices}), \
                unittest.mock.patch.multiple(s, PRIVATE=self.private, KEEPALIVE=self.state, CLUSTER_OP_LOCK=self.lock), \
                unittest.mock.patch.object(s.subprocess, 'Popen', popen):
            return s.keepalive_step(now)

    def test_idle_distributed_runtime_gets_no_stream(self):
        self.assertEqual(self.step(100.0), set())
        self.assertEqual(self.spawned, [])

    def test_stream_runs_only_while_tokens_are_produced_plus_a_short_tail(self):
        self.devices[0]['_processing'] = {'value': 1}
        self.assertEqual(self.step(100.0), {'192.168.1.2', '192.168.1.3'})
        self.assertEqual(sorted(p.argv[-1] for p in self.spawned), ['192.168.1.2', '192.168.1.3'])
        self.assertEqual(self.spawned[0].argv[:6], ['ping', '-q', '-i', '0.05', '-w', '120'])
        self.assertEqual((self.state['fired'], len(self.state['procs'])), (1, 2))
        self.step(101.0)
        self.assertEqual(len(self.spawned), 2)
        self.devices[0]['_processing'] = {'value': 0}
        self.step(119.0)
        self.assertEqual(len(self.state['procs']), 2)
        self.step(121.5)
        self.assertEqual(self.state['procs'], {})
        self.assertTrue(all(p.terminated for p in self.spawned))
        self.assertEqual(self.state['fired'], 1)

    def test_a_dashboard_request_in_flight_counts_as_work(self):
        self.lock.acquire()
        self.assertEqual(len(self.step(5.0)), 2)

    def test_single_device_and_unconfirmed_runtimes_are_left_alone(self):
        self.devices[0]['_processing'] = {'value': 1}
        self.cluster['assignments'] = [{'device_id': 'head'}]
        self.assertEqual(self.step(1.0), set())
        self.cluster['assignments'] = [{'device_id': 'head'}, {'device_id': 'w1'}]
        self.cluster['state'] = 'unknown'
        self.assertEqual(self.step(2.0), set())
        self.assertEqual(self.spawned, [])

    def test_ended_children_are_replaced_and_public_addresses_never_pinged(self):
        self.devices[0]['_processing'] = {'value': 1}
        self.private['w1']['transport'] = '8.8.8.8:5555'
        self.assertEqual(self.step(1.0), {'192.168.1.2'})
        self.spawned[0].ended = 0
        self.step(2.0)
        self.assertEqual(len(self.spawned), 2)
        self.assertEqual(self.state['fired'], 2)


class LinkLatencyTests(unittest.TestCase):
    def measure(self, answer, locked=False, phase='waiting', devices=None):
        devices = devices if devices is not None else [{'id': 'a', 'state': 'online', 'reservation': {'state': 'none'}}, {'id': 'b', 'state': 'online', 'reservation': {'state': 'none'}},
                                                         {'id': 'c', 'state': 'online', 'reservation': {'state': 'busy'}}, {'id': 'd', 'state': 'unknown', 'reservation': {'state': 'none'}}]
        private = {n: {'verified': True, 'transport': '10.0.0.%d:5555' % i, 'addresses': ['10.0.0.%d' % i]} for i, n in enumerate('abcd', 1)}
        state = {'latency': {'a|b': (99.0, 0)}, 'pair': 0}
        calls = []
        lock = s.threading.Lock()
        if locked:
            lock.acquire()

        def adb(transport, *args, timeout=3):
            calls.append((transport, args))
            if isinstance(answer, BaseException):
                raise answer
            return answer
        with unittest.mock.patch.dict(s.CACHE, {'devices': devices, 'benchmark_phase': {'state': phase}}), unittest.mock.patch.multiple(s, PRIVATE=private, UI_STATE=state, CLUSTER_OP_LOCK=lock, adb_run=adb):
            s.measure_link()
        return state, calls

    def test_one_echo_between_two_free_phones(self):
        state, calls = self.measure('64 bytes from 10.0.0.2: icmp_seq=1 ttl=64 time=3.42 ms\n')
        self.assertEqual(calls, [('10.0.0.1:5555', ('ping', '-c', '1', '-W', '1', '10.0.0.2'))])
        self.assertEqual(state['latency']['a|b'][0], 3.42)

    def test_no_answer_removes_the_old_value_instead_of_keeping_it(self):
        import subprocess
        for answer in ('1 packets transmitted, 0 received', subprocess.TimeoutExpired('adb', 4)):
            state, calls = self.measure(answer)
            self.assertNotIn('a|b', state['latency'])

    def test_never_measures_during_model_work_or_benchmarks(self):
        for kwargs in ({'locked': True}, {'phase': 'running'}, {'devices': [{'id': 'a', 'state': 'online', 'reservation': {'state': 'none'}}]}):
            state, calls = self.measure('time=1 ms', **kwargs)
            self.assertEqual(calls, [])
            self.assertEqual(state['latency']['a|b'][0], 99.0)


if __name__ == '__main__':
    unittest.main()
