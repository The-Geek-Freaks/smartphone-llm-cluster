import unittest

import phone_signals as s


def listing(caps, tops):
    return '\n'.join(str(x) for x in caps + tops) + '\n'


class ClockCapTest(unittest.TestCase):
    def test_uncapped_phone(self):
        tops = [1950000] * 4 + [2600000] * 3 + [3105000]
        cap = s.clock_cap(listing(tops, tops))
        self.assertEqual(cap, {'percent': 100, 'capped_cores': 0, 'cores': 8})
        self.assertFalse(s.is_capped(cap))

    def test_pixel_under_load_as_measured(self):
        tops = [1950000] * 4 + [2600000] * 3 + [3105000]
        caps = [1696000] * 4 + [1795000] * 3 + [3105000]
        cap = s.clock_cap(listing(caps, tops))
        self.assertEqual(cap, {'percent': 69, 'capped_cores': 7, 'cores': 8})
        self.assertTrue(s.is_capped(cap))

    def test_windows_line_ends_and_single_core(self):
        self.assertEqual(s.clock_cap('1800000\r\n2000000\r\n'), {'percent': 90, 'capped_cores': 1, 'cores': 1})
        self.assertFalse(s.is_capped(s.clock_cap('1800000\r\n2000000\r\n')))

    def test_unusable_listings(self):
        for bad in (None, 7, '', '\n', '1\n2\n3\n', 'x\n2\n', '0\n100\n', '100\n0\n', '200\n100\n', '-1\n2\n', '1.5\n2\n', '1\n' * 514):
            self.assertIsNone(s.clock_cap(bad), repr(bad)[:20])
        self.assertFalse(s.is_capped(None))
        self.assertFalse(s.is_capped({'percent': None}))


class BleViewTest(unittest.TestCase):
    NAMES = ['Flip4', 'Phone06', 'Phone08', 'LGV30', 'Pixel9Pro']

    def state(self, **over):
        base = {'service_running': True, 'send_requested': True, 'sending': True, 'listen_requested': False, 'listening': False,
                'slot': '', 'slot_id': '', 'send_error': '', 'listen_error': ''}
        base.update(over)
        return base

    def sighting(self, ident, age=5000, moved=6000, rssi=-40):
        return {'id': ident, 'rssi_dbm': rssi, 'age_ms': age, 'counter_age_ms': moved}

    def test_slot_ids_match_the_app(self):
        # Values the app itself reported on the phones (ble-state.json, 04.12.2026) and the list in BLE-HEARTBEAT.md.
        self.assertEqual((s.slot_id('Flip4'), s.slot_id('Phone06'), s.slot_id('Phone08')), ('486b', '4d6e', '5ee0'))

    def test_two_listeners_hear_each_other_and_a_third(self):
        states = {'Flip4': self.state(slot_id='486b', listening=True), 'Phone06': self.state(slot_id='4d6e', listening=True),
                  'Phone08': self.state(sending=False, send_error='permission_missing_bluetooth_advertise'), 'LGV30': self.state(), 'Pixel9Pro': None}
        sightings = {'Flip4': {'sightings': [self.sighting('4d6e', rssi=-37), self.sighting(s.slot_id('LGV30'), age=30000, moved=30000)]},
                     'Phone06': {'sightings': [self.sighting('486b', rssi=-46), self.sighting(s.slot_id('LGV30'), age=4000, moved=4000, rssi=-70), self.sighting('ffff')]}}
        view = s.ble_view(states, sightings, self.NAMES)
        self.assertEqual(view['senders'], ['Flip4', 'Phone06', 'LGV30'])
        self.assertEqual(view['listeners'], ['Flip4', 'Phone06'])
        self.assertEqual(view['problems'], {'Phone08': 'permission_missing_bluetooth_advertise'})
        self.assertEqual(view['heard']['Phone06'], {'by': 'Flip4', 'age_s': 5, 'rssi': -37, 'fresh': True})
        self.assertEqual(view['heard']['Flip4'], {'by': 'Phone06', 'age_s': 5, 'rssi': -46, 'fresh': True})
        self.assertEqual(view['heard']['LGV30'], {'by': 'Phone06', 'age_s': 4, 'rssi': -70, 'fresh': True})
        self.assertNotIn('Pixel9Pro', view['heard'])

    def test_old_sighting_or_frozen_counter_is_not_fresh(self):
        states = {'Flip4': self.state(listening=True), 'Phone06': self.state()}
        for item in (self.sighting('4d6e', age=60000, moved=60000), self.sighting('4d6e', age=3000, moved=200000), self.sighting('4d6e', age=3000, moved=None)):
            view = s.ble_view(states, {'Flip4': {'sightings': [item]}}, self.NAMES)
            self.assertFalse(view['heard']['Phone06']['fresh'])

    def test_fresh_sighting_wins_over_a_newer_looking_stale_one(self):
        states = {'Flip4': self.state(listening=True), 'Phone06': self.state(listening=True), 'LGV30': self.state()}
        lg = s.slot_id('LGV30')
        view = s.ble_view(states, {'Flip4': {'sightings': [self.sighting(lg, age=2000, moved=300000)]}, 'Phone06': {'sightings': [self.sighting(lg, age=20000, moved=20000)]}}, self.NAMES)
        self.assertEqual((view['heard']['LGV30']['by'], view['heard']['LGV30']['fresh']), ('Phone06', True))

    def test_listener_that_stopped_is_ignored(self):
        states = {'Flip4': self.state(listening=True, service_running=False), 'Phone06': self.state()}
        view = s.ble_view(states, {'Flip4': {'sightings': [self.sighting('4d6e')]}}, self.NAMES)
        self.assertEqual((view['listeners'], view['heard']), ([], {}))

    def test_junk_is_ignored(self):
        states = {'Flip4': self.state(listening=True), 'Phone06': 'x', 'LGV30': {}}
        sightings = {'Flip4': {'sightings': ['x', {'id': '4d6e'}, {'id': '4d6e', 'age_ms': -1}, {'id': '486b', 'age_ms': 1, 'counter_age_ms': 1}, {'id': 19822, 'age_ms': True}]}, 'Phone06': None}
        view = s.ble_view(states, sightings, self.NAMES + [None, 5])
        self.assertEqual(view['heard'], {})
        self.assertEqual(s.ble_view(None, None, []), {'senders': [], 'listeners': [], 'heard': {}, 'problems': {}})


if __name__ == '__main__':
    unittest.main()
