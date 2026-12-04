import subprocess
import unittest

import app_keeper

ON = {'adb': 'online', 'distai': 'online'}
APP_DOWN = {'adb': 'online', 'distai': 'offline'}
PHONE_DOWN = {'adb': 'unknown', 'distai': 'offline'}


class Clock:
    def __init__(self): self.t = 1000.0
    def __call__(self): return self.t


class AppKeeperTest(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.answer = True
        self.clock = Clock()
        def start(transport):
            self.calls.append(transport)
            if isinstance(self.answer, Exception): raise self.answer
            return self.answer
        self.keeper = app_keeper.AppKeeper(start=start, clock=self.clock)

    def passes(self, n, connectivity, reservation='free'):
        out = None
        for i in range(n):
            out = self.keeper.observe('Phone09', '192.0.2.9:5555', connectivity, reservation, 'stamp-%d' % (len(self.calls) * 100 + i))
        return out

    def test_app_that_answers_is_left_alone(self):
        self.assertIsNone(self.passes(10, ON))
        self.assertEqual(self.calls, [])

    def test_start_only_after_three_misses_in_a_row(self):
        self.assertIsNone(self.passes(2, APP_DOWN))
        self.assertEqual(self.calls, [])
        record = self.passes(1, APP_DOWN)
        self.assertEqual(self.calls, ['192.0.2.9:5555'])
        self.assertEqual((record['attempts'], record['last_result'], record['recovered_at']), (1, 'sent', None))

    def test_an_answer_in_between_resets_the_count(self):
        self.passes(2, APP_DOWN); self.passes(1, ON); self.passes(2, APP_DOWN)
        self.assertEqual(self.calls, [])

    def test_no_second_start_before_the_pause_is_over(self):
        self.passes(3, APP_DOWN)
        self.passes(20, APP_DOWN)
        self.assertEqual(len(self.calls), 1)
        self.clock.t += app_keeper.PAUSE_SECONDS
        record = self.passes(1, APP_DOWN)
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(record['attempts'], 2)

    def test_recovery_is_recorded_once(self):
        self.passes(3, APP_DOWN)
        record = self.keeper.observe('Phone09', '192.0.2.9:5555', ON, 'free', 'back')
        self.assertEqual(record['recovered_at'], 'back')
        record = self.keeper.observe('Phone09', '192.0.2.9:5555', ON, 'free', 'later')
        self.assertEqual(record['recovered_at'], 'back')

    def test_phone_that_does_not_answer_adb_is_not_touched(self):
        self.passes(10, PHONE_DOWN)
        self.assertEqual(self.calls, [])

    def test_phone_held_by_someone_else_is_not_touched(self):
        for state in app_keeper.HELD:
            self.passes(10, APP_DOWN, reservation=state)
        self.assertEqual(self.calls, [])

    def test_missing_transport_is_not_touched(self):
        for i in range(5):
            self.keeper.observe('Phone10', None, APP_DOWN, 'free', 's')
        self.assertEqual(self.calls, [])

    def test_refused_start_is_recorded_as_failed(self):
        self.answer = False
        record = self.passes(3, APP_DOWN)
        self.assertEqual((record['attempts'], record['last_result']), (1, 'failed'))
        self.keeper.observe('Phone09', '192.0.2.9:5555', ON, 'free', 'back')
        self.assertIsNone(self.keeper.observe('Phone09', '192.0.2.9:5555', ON, 'free', 'back')['recovered_at'])

    def test_adb_trouble_during_the_start_is_recorded_as_failed(self):
        for error in (OSError('gone'), subprocess.TimeoutExpired('adb', 10)):
            self.setUp(); self.answer = error
            self.assertEqual(self.passes(3, APP_DOWN)['last_result'], 'failed')

    def test_phones_are_counted_separately(self):
        self.passes(2, APP_DOWN)
        for i in range(3):
            self.keeper.observe('Flip4', '192.0.2.4:5555', APP_DOWN, 'free', 's')
        self.assertEqual(self.calls, ['192.0.2.4:5555'])

    def test_switched_off_watches_but_does_not_touch(self):
        for i in range(10):
            self.keeper.observe('Phone09', '192.0.2.9:5555', APP_DOWN, 'free', 's', enabled=False)
        self.assertEqual(self.calls, [])
        self.passes(2, APP_DOWN)
        self.assertEqual(self.calls, [])
        self.passes(1, APP_DOWN)
        self.assertEqual(len(self.calls), 1)

    def test_totals(self):
        self.assertEqual(self.keeper.totals(), {'attempts': 0, 'last_attempt_at': None})
        self.passes(3, APP_DOWN)
        for i in range(3):
            self.keeper.observe('Flip4', '192.0.2.4:5555', APP_DOWN, 'free', '2026-12-04T09:00:0%dZ' % i)
        totals = self.keeper.totals()
        self.assertEqual(totals['attempts'], 2)
        self.assertEqual(totals['last_attempt_at'], max('stamp-2', '2026-12-04T09:00:02Z'))

    def test_record_is_a_copy(self):
        record = self.passes(3, APP_DOWN)
        record['attempts'] = 99
        self.assertEqual(self.keeper.observe('Phone09', '192.0.2.9:5555', APP_DOWN, 'free', 's')['attempts'], 1)


class StartWorkerTest(unittest.TestCase):
    def run_with(self, returncode, stdout=b'', stderr=b''):
        seen = {}
        def fake(cmd, **kw):
            seen['cmd'] = cmd; seen['kw'] = kw
            return subprocess.CompletedProcess(cmd, returncode, stdout, stderr)
        original = app_keeper.subprocess.run
        app_keeper.subprocess.run = fake
        try: return app_keeper.start_worker('192.0.2.9:5555'), seen
        finally: app_keeper.subprocess.run = original

    def test_command_and_success(self):
        ok, seen = self.run_with(0, b'Starting service: Intent { act=worker_restore cmp=com.distai.app/.NodeService }\n')
        self.assertTrue(ok)
        self.assertEqual(seen['cmd'][:4], ['adb', '-s', '192.0.2.9:5555', 'shell'])
        self.assertEqual(tuple(seen['cmd'][4:]), app_keeper.START_COMMAND)
        self.assertEqual(seen['kw']['timeout'], 10)

    def test_error_text_or_exit_code_means_failure(self):
        self.assertFalse(self.run_with(0, b'Error: Not found; no service started.\n')[0])
        self.assertFalse(self.run_with(1)[0])


if __name__ == '__main__':
    unittest.main()
