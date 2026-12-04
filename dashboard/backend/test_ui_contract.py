import copy
import unittest

import ui_contract as u

GIB = 1024 ** 3


def metric(value=None, stale=False):
    return {'value': value, 'observed_at': '2026-12-04T08:00:00Z', 'source': 'test', 'stale': stale}


def device(name, **over):
    metrics = {
        'cpu_percent': metric(12.34), 'memory_total_bytes': metric(8 * GIB), 'memory_available_bytes': metric(2 * GIB),
        'storage_total_bytes': metric(128 * GIB), 'storage_used_bytes': metric(32 * GIB), 'temperature_c': metric(31.26),
        'battery_percent': metric(80), 'thermal_status': metric(0),
    }
    metrics.update(over.pop('metrics', {}))
    base = {'id': name, 'display_name': name + ' Phone', 'state': 'online', 'metrics': metrics,
            'reservation': {'state': 'none', 'owner': None, 'reason': None},
            'runtime': {'worker_ready': True}, '_status_info': {'charging': True, 'models': []}}
    base.update(over)
    return base


CLUSTER = {
    'state': 'active', 'coordinator_device_id': 'head',
    'model': {'name': 'Mistral-7B-Instruct-v0.3-Q4_K_M.gguf'},
    'assignments': [{'device_id': 'head', 'role': 'coordinator', 'observed': 'confirmed'}],
    'model_profile': {'model_id': 'Mistral-7B-Instruct-v0.3-Q4_K_M.gguf', 'size_bytes': 4372812000, 'layers': 32},
    'live_tokens_per_second': metric(),
    'last_request_tokens_per_second': metric(3.0096),
    'evidence': {'runtime_stale': False, 'detail': 'single_device_runtime_confirmed', 'runtime_confirmed_at': '2026-12-04T08:00:00Z'},
}
CONTROL = {'state': 'active', 'instance_id': 'inst', 'error': None, 'plan': {
    'model': {'id': 'Mistral-7B-Instruct-v0.3-Q4_K_M.gguf', 'layers': 32}, 'coordinator_device_id': 'head', 'context_tokens': 2048,
    'assignments': [{'device_id': 'head', 'role': 'coordinator', 'layer_start': 0, 'layer_end_exclusive': 32, 'estimated_bytes': 4640489472}]}}


class NodeTests(unittest.TestCase):
    def test_observed_values_are_reshaped_without_additions(self):
        n = u.node(device('head'), {'role': 'coordinator'}, set())
        self.assertEqual((n['id'], n['model'], n['ramGb'], n['ramUsed'], n['cpu'], n['tempC'], n['battery'], n['charging']),
                         ('head', 'head Phone', 8.0, 0.75, 12.3, 31.3, 80, True))
        self.assertEqual((n['shareGb'], n['shareUsed'], n['down'], n['throttled'], n['lowPower'], n['solo']), (128, 0.25, False, False, False, False))
        self.assertEqual(n['roles'], ['Koordinator'])
        for absent in ('watt', 'cores', 'hist', 'heat'):
            self.assertNotIn(absent, n)

    def test_unknown_stays_absent_instead_of_becoming_zero(self):
        d = device('p', metrics={k: metric() for k in ('cpu_percent', 'memory_total_bytes', 'memory_available_bytes', 'storage_total_bytes',
                                                       'storage_used_bytes', 'temperature_c', 'battery_percent', 'thermal_status')},
                   _status_info={})
        n = u.node(d, None, set())
        for absent in ('ramGb', 'ramUsed', 'cpu', 'tempC', 'battery', 'charging', 'shareGb', 'shareUsed', 'watt'):
            self.assertNotIn(absent, n)
        self.assertFalse(n['lowPower'])

    def test_measured_extras_pass_through(self):
        d = device('p', _core_percent=[1.04, 99.96], _watt=3.456)
        n = u.node(d, None, {'p'}, {'hist': [1.0, 2.0], 'heat': []})
        self.assertEqual((n['cores'], n['watt'], n['solo'], n['hist']), ([1.0, 100.0], 3.46, True, [1.0, 2.0]))
        self.assertNotIn('heat', n)
        self.assertNotIn('cores', u.node(device('p', _core_percent=[1, None]), None, set()))

    def test_state_flags(self):
        self.assertTrue(u.node(device('p', state='unknown'), None, set())['down'])
        leased = device('p', state='unknown', reservation={'state': 'busy', 'owner': 'phone-preservation'})
        n = u.node(leased, None, set())
        self.assertFalse(n['down'])
        self.assertIn('Sicherung', n['roles'])
        self.assertTrue(u.node(device('p', state='thermal_hold'), None, set())['throttled'])
        self.assertTrue(u.node(device('p', state='thermal_hold'), None, set())['hot'])
        self.assertTrue(u.node(device('p', metrics={'thermal_status': metric(3)}), None, set())['hot'])
        self.assertTrue(u.node(device('p', metrics={'thermal_status': metric(3)}), None, set())['throttled'])
        self.assertFalse(u.node(device('p', metrics={'thermal_status': metric(3, stale=True)}), None, set())['throttled'])
        self.assertTrue(u.node(device('p', metrics={'battery_percent': metric(19)}), None, set())['lowPower'])
        self.assertEqual(u.node(device('p', runtime={}), None, set())['roles'], [])
        self.assertEqual(u.node(device('p', thermal_guard={'role': 'worker_only'}), {'role': 'worker'}, set())['roles'], ['LLM-Schichten', 'nur Worker'])

    def test_operator_holds_show_as_roles(self):
        self.assertEqual(u.node(device('p', _holds=['battery']), None, set())['roles'], ['Akkuschutz'])
        self.assertEqual(u.node(device('p', _holds=['solo']), None, {'p'})['roles'], [])
        self.assertEqual(u.node(device('p', _holds=['battery']), {'role': 'worker'}, set())['roles'], ['LLM-Schichten'])
        self.assertEqual(u.node(device('p', _holds='battery'), None, set())['roles'], ['bereit'])

    def test_last_known_value_survives_staleness_for_display(self):
        n = u.node(device('p', state='unknown', metrics={'battery_percent': metric(55, stale=True)}), None, set())
        self.assertEqual(n['battery'], 55)
        self.assertTrue(n['down'])


class ModelTests(unittest.TestCase):
    def test_label(self):
        self.assertEqual(u.model_label('Mistral-7B-Instruct-v0.3-Q4_K_M.gguf'), ('Mistral 7B Instruct v0.3', 'Q4_K_M'))
        self.assertEqual(u.model_label('SmolLM2-135M-Instruct-Q4_K_M.gguf'), ('SmolLM2 135M Instruct', 'Q4_K_M'))
        self.assertEqual(u.model_label('plain.gguf'), ('plain', None))

    def test_managed_single_device_model(self):
        head = device('head', _rss={'value': 5 * GIB})
        m = u.models(CLUSTER, CONTROL, [head])[0]
        self.assertEqual((m['id'], m['name'], m['mode'], m['hosts'], m['layers'], m['context']), ('Mistral-7B-Instruct-v0.3-Q4_K_M.gguf', 'Mistral 7B Instruct v0.3', 'solo', ['head'], 32, 2048))
        self.assertEqual(m['meta'], 'Q4_K_M · 4,1 GB · Kontext 2048')
        self.assertEqual(m['split'], [{'id': 'head', 'from': 1, 'to': 32, 'count': 32}])
        self.assertEqual((m['ramGb'], m['ramKind']), (5.0, 'process_rss'))
        self.assertEqual((m['tokPerSec'], m['rateKind'], m['confirmed'], m['instance']), (3.01, 'last_request', True, 'inst'))

    def test_memory_falls_back_in_declared_order(self):
        self.assertEqual(u.models(CLUSTER, CONTROL)[0]['ramKind'], 'plan_estimate')
        self.assertEqual(u.models(CLUSTER, None)[0]['ramKind'], 'file_size')
        bare = copy.deepcopy(CLUSTER)
        bare['model_profile'] = {}
        m = u.models(bare, None)[0]
        self.assertNotIn('ramGb', m)
        self.assertNotIn('layers', m)

    def test_live_rate_wins_and_stale_rate_is_dropped(self):
        live = copy.deepcopy(CLUSTER)
        live['live_tokens_per_second'] = metric(7.777)
        self.assertEqual((u.models(live, None)[0]['tokPerSec'], u.models(live, None)[0]['rateKind']), (7.78, 'live'))
        old = copy.deepcopy(CLUSTER)
        old['last_request_tokens_per_second'] = metric(3.0, stale=True)
        self.assertNotIn('tokPerSec', u.models(old, None)[0])

    def test_plan_of_another_runtime_is_ignored(self):
        other = copy.deepcopy(CONTROL)
        other['plan']['coordinator_device_id'] = 'elsewhere'
        m = u.models(CLUSTER, other)[0]
        self.assertNotIn('split', m)
        self.assertNotIn('managed', m)
        stopped = dict(CONTROL, state='stopping')
        self.assertNotIn('split', u.models(CLUSTER, stopped)[0])

    def test_shared_model_and_unconfirmed_runtime(self):
        shared = copy.deepcopy(CLUSTER)
        shared['assignments'].append({'device_id': 'w1', 'role': 'worker', 'observed': 'configured'})
        shared['state'] = 'unknown'
        m = u.models(shared, None)[0]
        self.assertEqual((m['mode'], m['hosts'], m['confirmed']), ('shared', ['head', 'w1'], False))
        self.assertEqual(u.models({'state': 'unknown', 'model': None}, None), [])

    def test_library_states(self):
        catalog = [{'id': 'Mistral-7B-Instruct-v0.3-Q4_K_M.gguf', 'size_bytes': 4372812000, 'layers': 32}, {'id': 'SmolLM2-135M-Instruct-Q4_K_M.gguf', 'size_bytes': 105454432, 'layers': 30}, {'bad': 1}]
        lib = u.library(catalog, CLUSTER, CONTROL)
        self.assertEqual([(x['id'][:4], x['state'], x['progress']) for x in lib], [('Mist', 'loaded', 100), ('Smol', 'available', 0)])
        self.assertEqual(lib[1]['meta'], '0,1 GB · 30 Schichten · Q4_K_M')
        starting = {'state': 'starting', 'plan': {'model': {'id': 'SmolLM2-135M-Instruct-Q4_K_M.gguf'}}}
        lib = u.library(catalog, {'model': None}, starting)
        self.assertEqual((lib[1]['state'], lib[1]['phase'], lib[0]['state']), ('loading', 'starting', 'available'))


class FitTests(unittest.TestCase):
    def test_calculator_advice_is_worded_per_case(self):
        self.assertEqual(u.fit_text({'mode': 'solo', 'devices': ['Pixel9Pro'], 'expected_tokens_per_second': 4.47}), 'passt ganz auf Pixel9Pro · etwa 4,5 Tok/s erwartet')
        self.assertEqual(u.fit_text({'mode': 'solo', 'devices': ['a'], 'expected_tokens_per_second': None}), 'passt ganz auf a')
        self.assertEqual(u.fit_text({'mode': 'shared', 'devices': ['a', 'b'], 'layer_counts': {'a': 30, 'b': 2}}), 'nur verteilt: a 30 + b 2')
        self.assertEqual(u.fit_text({'mode': None, 'reason': 'insufficient_per_node_memory'}), 'passt gerade auf keine Kombination der bereiten Handys')
        for nothing in (None, {}, {'mode': None, 'reason': 'unknown'}, {'mode': 'solo', 'devices': []}):
            self.assertIsNone(u.fit_text(nothing))

    def test_library_carries_the_advice(self):
        catalog = [{'id': 'm.gguf', 'size_bytes': 10, 'layers': 2}]
        self.assertEqual(u.library(catalog, {}, None, {'m.gguf': {'mode': 'solo', 'devices': ['a']}})[0]['fit'], 'passt ganz auf a')
        self.assertNotIn('fit', u.library(catalog, {}, None)[0])


class GroupTests(unittest.TestCase):
    def test_programs_report_counted_progress_only(self):
        a = device('a', preservation={'verified_files': 90, 'pending_files': 10, 'media_count': 5, 'media_status': 'partial'},
                   cleanup_progress={'selected_files': 100, 'unlinked_files': 25})
        b = device('b', preservation={'verified_files': None})
        pending = device('slot', state='pending', preservation={'verified_files': 1})
        out = {p['id']: p for p in u.programs([a, b, pending])}
        self.assertEqual((out['preservation']['hosts'], out['preservation']['progress']), (['a'], 90.0))
        self.assertEqual((out['media']['hosts'], out['media']['progress']), (['a'], None))
        self.assertEqual(out['cleanup']['progress'], 25.0)
        done = device('a', preservation={'verified_files': 5, 'pending_files': 0, 'media_count': 5, 'media_status': 'verified_subset'})
        out = {p['id']: p for p in u.programs([done])}
        self.assertEqual((out['preservation']['progress'], out['media']['progress']), (100.0, 100))
        self.assertNotIn('cleanup', out)
        self.assertEqual(u.programs([b]), [])

    def test_host_column_stays_short(self):
        ids = ['a', 'b', 'c', 'd', 'e']
        self.assertEqual(u.host_list(ids, ids), ['alle 5'])
        self.assertEqual(u.host_list(ids[:4], ids), ['a', 'b', '+2'])
        self.assertEqual(u.host_list(ids[:3], ids), ['a', 'b', '+1'])
        self.assertEqual(u.host_list(ids[:2], ids[:2]), ['a', 'b'])

    def test_volumes_add_up_to_used_storage(self):
        catalog = [{'id': 'm.gguf', 'size_bytes': 4 * GIB}]
        a = device('a', _status_info={'models': ['m.gguf', 'unknown.gguf']})
        b = device('b', _status_info={'models': ['m.gguf']})
        off = device('c', state='unknown')
        vols = u.volumes([a, b, off], catalog, set())
        self.assertEqual(vols, [{'name': 'Modelle (GGUF)', 'gb': 8, 'copies': 2}, {'name': 'System, Apps, übrige Daten', 'gb': 56, 'copies': 1}])
        self.assertEqual(sum(v['gb'] for v in vols), 64)
        self.assertEqual(u.volumes([a, b], catalog, {'b'}), [{'name': 'Modelle (GGUF)', 'gb': 4, 'copies': 1}, {'name': 'System, Apps, übrige Daten', 'gb': 28, 'copies': 1}])
        self.assertEqual(u.volumes([off], catalog, set()), [])

    def test_alerts(self):
        self.assertEqual(u.alerts({'collector': {'state': 'ok'}, 'cluster': {'state': 'active'}}, None), [])
        out = u.alerts({'collector': {'state': 'degraded', 'last_success_at': '2026-12-04T08:00:00Z'}, 'cluster': {'state': 'degraded'}}, {'error': 'x' * 300})
        self.assertEqual([a['level'] for a in out], ['warn', 'warn', 'warn'])
        self.assertLessEqual(len(out[1]['text']), 140)

    def test_app_alerts(self):
        silent = {'adb': 'online', 'distai': 'offline'}
        up = {'adb': 'online', 'distai': 'online'}
        snap = lambda *devices: {'generated_at': '2026-12-04T08:10:00Z', 'devices': list(devices)}
        self.assertEqual(u.app_alerts(snap(device('a', connectivity=up), device('b'), device('slot', state='pending', connectivity=silent), 'junk')), [])
        # phone gone altogether: not this alert's business
        self.assertEqual(u.app_alerts(snap(device('a', connectivity={'adb': 'unknown', 'distai': 'offline'}))), [])
        out = u.app_alerts(snap(device('a', connectivity=silent)), {'a': {'label': 'ZTE Blade'}})
        self.assertEqual(out, [{'level': 'warn', 'text': 'Cluster-App auf ZTE Blade antwortet nicht', 'time': ''}])
        sent = {'attempts': 1, 'last_attempt_at': '2026-12-04T08:09:00Z', 'last_result': 'sent', 'recovered_at': None}
        out = u.app_alerts(snap(device('a', connectivity=silent, _app_keeper=sent)))
        self.assertEqual(out[0]['text'], 'Cluster-App auf a Phone antwortet nicht – Neustart angestoßen')
        self.assertRegex(out[0]['time'], r'^\d\d:\d\d:\d\d$')
        out = u.app_alerts(snap(device('a', connectivity=silent, _app_keeper=dict(sent, last_result='failed'))))
        self.assertTrue(out[0]['text'].endswith('Neustart fehlgeschlagen'))
        back = dict(sent, recovered_at='2026-12-04T08:09:30Z')
        out = u.app_alerts(snap(device('a', connectivity=up, _app_keeper=back)))
        self.assertEqual((out[0]['level'], out[0]['text']), ('info', 'Cluster-App auf a Phone war gestoppt und wurde neu gestartet'))
        # the note goes away after half an hour, and an unreadable time shows nothing
        old = dict(sent, recovered_at='2026-12-04T07:30:00Z')
        self.assertEqual(u.app_alerts(snap(device('a', connectivity=up, _app_keeper=old))), [])
        self.assertEqual(u.app_alerts({'generated_at': 't', 'devices': [device('a', connectivity=up, _app_keeper=back)]}), [])
        built = u.build(snap(device('a', connectivity=silent)), {'labels': {'a': {'label': 'ZTE Blade'}}, 'alerts': [{'level': 'info', 'text': 'n'}]})
        self.assertEqual([x['text'] for x in built['alerts']], ['Cluster-App auf ZTE Blade antwortet nicht', 'n'])

    def test_clock_cap_and_bluetooth_on_the_node(self):
        capped = {'percent': 69, 'capped_cores': 7, 'cores': 8, 'capped': True, 'observed_at': '2026-12-04T08:09:00Z'}
        free = dict(capped, percent=100, capped_cores=0, capped=False)
        n = u.node(device('a', _clock_cap=capped), None, set())
        self.assertEqual((n['throttled'], n['hot'], n['clockPercent']), (True, False, 69))
        self.assertIn('gedrosselt · Takt 69 %', n['roles'])
        n = u.node(device('a', _clock_cap=free), None, set())
        self.assertEqual((n['throttled'], n['clockPercent']), (False, 100))
        self.assertEqual(n['roles'], ['bereit'])
        for junk in (None, 'x', {}, {'percent': None, 'capped': True}):
            n = u.node(device('a', _clock_cap=junk), None, set())
            self.assertNotIn('clockPercent', n)
            self.assertFalse(n['throttled'])
        ble = {'senders': ['a', 'b'], 'listeners': ['b'], 'heard': {'a': {'by': 'b', 'age_s': 4, 'rssi': -40, 'fresh': True}, 'c': {'by': 'b', 'age_s': 300, 'rssi': -80, 'fresh': False}}}
        self.assertEqual(u.node(device('a'), None, set(), ble=u.ble_entry(ble, 'a'))['roles'], ['bereit', 'Bluetooth: gehört'])
        self.assertEqual(u.node(device('b'), None, set(), ble=u.ble_entry(ble, 'b'))['roles'], ['bereit', 'Bluetooth: sendet', 'Bluetooth: hört mit'])
        self.assertEqual(u.node(device('c'), None, set(), ble=u.ble_entry(ble, 'c'))['roles'], ['bereit'])
        self.assertIsNone(u.ble_entry(ble, 'd'))
        self.assertIsNone(u.ble_entry(None, 'a'))
        built = u.build({'generated_at': 't', 'devices': [device('a'), device('b')]}, {'ble': ble})
        self.assertEqual([n['roles'] for n in built['nodes']], [['bereit', 'Bluetooth: gehört'], ['bereit', 'Bluetooth: sendet', 'Bluetooth: hört mit']])

    def test_front_state_on_the_node_and_in_the_alerts(self):
        dark = device('a', _front={'awake': False, 'app_in_front': False})
        behind = device('a', _front={'awake': True, 'app_in_front': False})
        self.assertEqual(u.node(dark, None, set())['roles'], ['bereit', 'Bildschirm aus · gebremst'])
        self.assertEqual(u.node(behind, None, set())['roles'], ['bereit', 'App nicht vorne · gebremst'])
        self.assertEqual(u.node(device('a', _front={'awake': True, 'app_in_front': True}), None, set())['roles'], ['bereit'])
        # a phone whose app does not run gets no such chip; an unreadable reading neither
        self.assertEqual(u.node(device('a', runtime={'worker_ready': False}, _front={'awake': False}), None, set())['roles'], [])
        self.assertEqual(u.node(device('a', _front='x'), None, set())['roles'], ['bereit'])
        snap = {'generated_at': 't', 'devices': [device('a'), device('b'), device('slot', state='pending')]}
        front = {'a': {'state': 'resting', 'attempts': 3, 'last_attempt_at': '2026-12-04T08:09:00Z', 'last_result': 'sent'},
                 'b': {'state': 'behind', 'attempts': 1, 'last_attempt_at': '2026-12-04T08:09:00Z', 'last_result': 'sent'}, 'slot': {'state': 'resting'}}
        out = u.front_alerts(snap, {'a': {'label': 'LG V30'}}, front)
        self.assertEqual([x['text'] for x in out], ['LG V30 lässt sich nicht nach vorn holen (Bildschirm oder App) – läuft gebremst'])
        self.assertEqual(u.front_alerts(snap, None, None), [])
        self.assertEqual([x['text'] for x in u.build(snap, {'front': front})['alerts']], ['a Phone lässt sich nicht nach vorn holen (Bildschirm oder App) – läuft gebremst'])

    def test_a_hot_battery_raises_an_alert(self):
        hot = device('a', metrics={'temperature_c': metric(46.4)})
        warm = device('b', metrics={'temperature_c': metric(44.9)})
        old = device('c', metrics={'temperature_c': metric(50.0, stale=True)})
        out = u.signal_alerts({'devices': [hot, warm, old, device('slot', state='pending', metrics={'temperature_c': metric(60.0)})]}, {'a': {'label': 'Pixel 9 Pro'}})
        self.assertEqual([(a['level'], a['text']) for a in out], [('warn', 'Pixel 9 Pro ist heiß: 46 °C am Akku')])

    def test_signal_alerts(self):
        capped = {'percent': 69, 'capped': True, 'observed_at': '2026-12-04T08:09:00Z'}
        ble = {'observed_at': '2026-12-04T08:09:30Z', 'heard': {'gone': {'by': 'x', 'age_s': 3, 'fresh': True}, 'stale': {'by': 'x', 'age_s': 400, 'fresh': False},
                                                             'here': {'by': 'x', 'age_s': 3, 'fresh': True}, 'held': {'by': 'x', 'age_s': 3, 'fresh': True}}}
        devices = [device('hot', _clock_cap=capped), device('idle', _clock_cap=capped),
                   device('gone', state='unknown', connectivity={'adb': 'unknown', 'distai': 'unknown'}),
                   device('stale', state='offline', connectivity={'adb': 'offline', 'distai': 'offline'}),
                   device('here', connectivity={'adb': 'online', 'distai': 'online'}),
                   device('held', state='unknown', connectivity={'adb': 'suspended', 'distai': 'suspended'}),
                   device('slot', state='pending', _clock_cap=capped), 'junk']
        out = u.signal_alerts({'devices': devices}, {'hot': {'label': 'Pixel 9 Pro'}}, ble, {'hot', 'slot'})
        self.assertEqual([a['text'] for a in out], ['Pixel 9 Pro drosselt wegen Wärme – Takt auf 69 %',
                                                    'gone Phone antwortet nicht über WLAN, sendet aber noch per Bluetooth – das Gerät läuft'])
        self.assertTrue(all(a['level'] == 'warn' and a['time'] for a in out))
        self.assertEqual(u.signal_alerts({'devices': devices}, None, None, ()), [])
        cluster = dict(CLUSTER, assignments=[{'device_id': 'hot', 'role': 'coordinator', 'observed': 'confirmed'}])
        built = u.build({'generated_at': 't', 'cluster': cluster, 'devices': [device('hot', _clock_cap=capped)]}, {})
        self.assertEqual([a['text'] for a in built['alerts']], ['hot Phone drosselt wegen Wärme – Takt auf 69 %'])

    def test_clock(self):
        self.assertRegex(u.clock('2026-12-04T08:00:00Z'), r'^\d\d:\d\d:\d\d$')
        self.assertRegex(u.clock(1796372586), r'^\d\d:\d\d:\d\d$')
        for bad in (None, '', 'x', True, float('inf')):
            self.assertEqual(u.clock(bad), '')

    def test_build_shape_and_extras(self):
        snapshot = {'generated_at': 't', 'collector': {'state': 'ok'}, 'cluster': CLUSTER,
                    'model_memory': {'total_bytes': 10, 'usable_bytes': 5, 'unrelated': 1},
                    'devices': [device('head'), device('slot', state='pending'), 'junk', {'no': 'id'}]}
        out = u.build(snapshot, {'control': CONTROL, 'catalog': [{'id': 'Mistral-7B-Instruct-v0.3-Q4_K_M.gguf', 'size_bytes': 4372812000, 'layers': 32}],
                                 'requests': [{'time': 'x'}], 'schedule': [{'id': 's'}], 'rules': [{'id': 'r'}], 'alerts': [{'level': 'info', 'text': 'n'}],
                                 'mesh': {'rows': [{'name': 'WLAN'}]}, 'lb': {'rps': 0}, 'total': [1.0, 2.0],
                                 'history': {'head': {'hist': [5.0], 'heat': [30.0]}}, 'unavailable': ['lb', 'containers']})
        self.assertEqual([n['id'] for n in out['nodes']], ['head'])
        self.assertEqual((out['nodes'][0]['hist'], out['nodes'][0]['heat']), ([5.0], [30.0]))
        self.assertIn('1 freie Plätze', out['discovery']['note'])
        self.assertIsNone(out['discovery']['pending'])
        self.assertEqual(out['models'][0]['hosts'], ['head'])
        self.assertEqual(out['llm']['library'][0]['state'], 'loaded')
        self.assertEqual((out['llm']['requests'], out['schedule'], out['rules']), ([{'time': 'x'}], [{'id': 's'}], [{'id': 'r'}]))
        self.assertEqual(out['mesh'], {'flights': [], 'recent': [], 'latency': {}, 'rows': [{'name': 'WLAN'}]})
        self.assertEqual((out['containers'], out['catalog'], out['heal'], out['tasks']), ([], [], None, []))
        self.assertEqual(out['alerts'], [{'level': 'info', 'text': 'n'}])
        self.assertEqual((out['lb'], out['total']), ({'rps': 0}, [1.0, 2.0]))
        self.assertEqual(out['live']['modelMemory']['usable_bytes'], 5)
        self.assertNotIn('unrelated', out['live']['modelMemory'])
        self.assertEqual(out['live']['unavailable'], ['containers', 'lb'])
        empty = u.build({})
        self.assertEqual((empty['nodes'], empty['models'], empty['herdr']['connected']), ([], [], False))
        self.assertNotIn('lb', empty)
        self.assertNotIn('total', empty)


if __name__ == '__main__':
    unittest.main()
