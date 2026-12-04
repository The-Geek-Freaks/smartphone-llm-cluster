import subprocess
import unittest

import front_keeper as fk

FRONT = {'awake': True, 'app_in_front': True}
DARK = {'awake': False, 'app_in_front': False}
BEHIND = {'awake': True, 'app_in_front': False}


class Clock:
    def __init__(self): self.t = 5000.0
    def __call__(self): return self.t


class ParseTest(unittest.TestCase):
    def test_readings_from_real_phones(self):
        # OnePlus 8 Pro (Android 13) with the app in front, Pixel dozing, LG V30 (Android 9) on its launcher
        self.assertEqual(fk.parse_front('mWakefulness=Awake\n  mCurrentFocus=Window{9f1c2d3 u0 com.distai.app/com.distai.app.MainActivity}\n'), FRONT)
        self.assertEqual(fk.parse_front('mWakefulness=Dozing\n  mCurrentFocus=Window{aeb339d u0 NotificationShade}\n'), DARK)
        self.assertEqual(fk.parse_front('mWakefulness=Awake\r\n  mCurrentFocus=Window{be59dd3 u0 com.android.settings/com.android.settings.FallbackHome}\r\n'), BEHIND)
        self.assertEqual(fk.parse_front('mWakefulness=Asleep\n  mCurrentFocus=null\n'), DARK)
        # another app whose name merely starts like ours is not ours
        self.assertEqual(fk.parse_front('mWakefulness=Awake\n mCurrentFocus=Window{1 u0 com.distai.app.other/x.Main}\n'), BEHIND)

    def test_foldable_with_one_focus_line_per_display(self):
        # Z Flip4, opened, 04.12.2026: the cover screen has no focus, the main screen shows the app
        flip = ('mWakefulness=Awake\n  mCurrentFocus=null\n'
                '  mCurrentFocus=Window{8006978 u0 com.distai.app/com.distai.app.MainActivity}\n')
        self.assertEqual(fk.parse_front(flip), FRONT)
        other = flip.replace('com.distai.app/com.distai.app.MainActivity', 'com.sec.android.app.launcher/x.Home')
        self.assertEqual(fk.parse_front(other), BEHIND)
        self.assertIn('grep mCurrentFocus | head', fk.READ_COMMAND)

    def test_unusable_readings(self):
        for bad in (None, 7, '', 'mCurrentFocus=Window{1 u0 com.distai.app/x.Main}', 'error: device offline'):
            self.assertIsNone(fk.parse_front(bad))

    def test_old_settings(self):
        self.assertEqual(fk.parse_old('stay=0 mode=1 level=102\n'), {'stay': '0', 'mode': '1', 'level': '102'})
        self.assertEqual(fk.parse_old('stay=null mode= level=30'), {'level': '30'})
        self.assertEqual(fk.parse_old(None), {})


class CommandTest(unittest.TestCase):
    def run_with(self, call, returncode=0, stdout=b'done\n'):
        seen = {}
        def fake(cmd, **kw):
            seen['cmd'] = cmd; seen['kw'] = kw
            return subprocess.CompletedProcess(cmd, returncode, stdout, b'')
        original = fk.subprocess.run
        fk.subprocess.run = fake
        try: return call(), seen
        finally: fk.subprocess.run = original

    def test_bring_to_front(self):
        ok, seen = self.run_with(lambda: fk.bring_to_front('192.0.2.9:5555'))
        self.assertTrue(ok)
        self.assertEqual(seen['cmd'][:4], ['adb', '-s', '192.0.2.9:5555', 'shell'])
        script = seen['cmd'][4]
        for part in ('svc power stayon true', 'KEYCODE_WAKEUP', 'wm dismiss-keyguard', 'cmd statusbar collapse', 'screen_brightness 1', 'am start -n "$a"', 'monkey -p com.distai.app'):
            self.assertIn(part, script)
        self.assertLess(script.index('cmd statusbar collapse'), script.index('am start'))
        self.assertFalse(self.run_with(lambda: fk.bring_to_front('x'), returncode=1)[0])
        self.assertFalse(self.run_with(lambda: fk.bring_to_front('x'), stdout=b'')[0])

    def test_restore_puts_back_only_what_was_read(self):
        ok, seen = self.run_with(lambda: fk.restore('192.0.2.9:5555', {'stay': '3', 'mode': '1', 'level': '102'}))
        self.assertTrue(ok)
        script = seen['cmd'][4]
        self.assertIn('settings put global stay_on_while_plugged_in 3', script)
        self.assertIn('settings put system screen_brightness_mode 1', script)
        self.assertIn('settings put system screen_brightness 102', script)
        self.assertIn('KEYCODE_SLEEP', script)
        ok, seen = self.run_with(lambda: fk.restore('192.0.2.9:5555', {'level': '5; reboot'}))
        self.assertEqual(seen['cmd'][4].count('settings put'), 1)
        self.assertIn('stay_on_while_plugged_in 0', seen['cmd'][4])
        self.assertNotIn('reboot', seen['cmd'][4])

    def test_read_old(self):
        found, seen = self.run_with(lambda: fk.read_old('192.0.2.9:5555'), stdout=b'stay=0 mode=1 level=40\n')
        self.assertEqual(found, {'stay': '0', 'mode': '1', 'level': '40'})


class KeeperTest(unittest.TestCase):
    def setUp(self):
        self.brought, self.read, self.put_back = [], [], []
        self.answer = True
        self.clock = Clock()
        def bring(transport):
            self.brought.append(transport)
            if isinstance(self.answer, Exception): raise self.answer
            return self.answer
        def read(transport):
            self.read.append(transport)
            return {'stay': '0', 'mode': '1', 'level': '77'}
        def put_back(transport, old):
            self.put_back.append((transport, old)); return True
        self.keeper = fk.FrontKeeper(bring=bring, read=read, put_back=put_back, clock=self.clock)

    def look(self, front, device='Flip4', transport='192.0.2.4:5555', running=True, reservation='free', enabled=True, stamp='s'):
        return self.keeper.observe(device, transport, front, running, reservation, stamp, enabled=enabled)

    def test_phone_in_front_is_left_alone(self):
        self.assertIsNone(self.look(FRONT))
        self.assertEqual((self.brought, self.read), ([], []))

    def test_dark_phone_is_brought_to_front_once_per_pause(self):
        record = self.look(DARK, stamp='first')
        self.assertEqual((record['state'], record['attempts'], record['last_attempt_at'], record['last_result']), ('behind', 1, 'first', 'sent'))
        self.assertEqual((self.brought, self.read), (['192.0.2.4:5555'], ['192.0.2.4:5555']))
        self.assertEqual(self.keeper.old, {'Flip4': {'stay': '0', 'mode': '1', 'level': '77'}})
        for i in range(5): self.look(DARK)
        self.assertEqual(len(self.brought), 1)
        self.clock.t += fk.PAUSE_SECONDS
        self.look(BEHIND)
        self.assertEqual(len(self.brought), 2)
        self.assertEqual(len(self.read), 1)       # the settings as found are read only before the first change

    def test_success_is_seen_on_the_next_reading(self):
        self.look(DARK)
        self.assertEqual(self.look(FRONT)['state'], 'front')

    def test_gives_a_stubborn_phone_a_rest(self):
        for i in range(fk.GIVE_UP_AFTER):
            record = self.look(DARK)
            self.clock.t += fk.PAUSE_SECONDS
        self.assertEqual((record['state'], record['attempts']), ('resting', fk.GIVE_UP_AFTER))
        for i in range(5):
            self.assertEqual(self.look(DARK)['state'], 'resting')
            self.clock.t += fk.PAUSE_SECONDS
        self.assertEqual(len(self.brought), fk.GIVE_UP_AFTER)
        self.clock.t += fk.REST_SECONDS
        self.look(DARK)
        self.assertEqual(len(self.brought), fk.GIVE_UP_AFTER + 1)

    def test_forced_attempt_ignores_pause_and_rest(self):
        self.look(DARK)
        self.keeper.observe('Flip4', '192.0.2.4:5555', DARK, True, 'free', 's', force=True)
        self.assertEqual(len(self.brought), 2)
        for i in range(fk.GIVE_UP_AFTER):
            self.look(DARK); self.clock.t += fk.PAUSE_SECONDS
        self.assertEqual(self.look(DARK)['state'], 'resting')
        n = len(self.brought)
        self.keeper.observe('Flip4', '192.0.2.4:5555', DARK, True, 'free', 's', force=True)
        self.assertEqual(len(self.brought), n + 1)
        # forced or not: a phone that is in front already, or held by another job, is not touched
        self.keeper.observe('Flip4', '192.0.2.4:5555', FRONT, True, 'free', 's', force=True)
        self.keeper.observe('Flip4', '192.0.2.4:5555', DARK, True, 'busy', 's', force=True)
        self.assertEqual(len(self.brought), n + 1)
        self.assertEqual(set(self.keeper.records()), {'Flip4'})

    def test_not_touched_when_off_held_stopped_or_unknown(self):
        self.look(DARK, enabled=False)
        self.look(DARK, running=False)
        for state in fk.HELD: self.look(DARK, reservation=state)
        self.look(None)
        self.look(DARK, transport=None)
        self.assertEqual(self.brought, [])

    def test_adb_trouble_counts_as_failed(self):
        for error in (OSError('gone'), subprocess.TimeoutExpired('adb', 20)):
            self.setUp(); self.answer = error
            self.assertEqual(self.look(DARK)['last_result'], 'failed')

    def test_totals_and_release(self):
        self.assertEqual(self.keeper.totals(), {'attempts': 0, 'last_attempt_at': None})
        self.look(DARK, stamp='2026-12-04T14:00:00Z')
        self.look(DARK, device='Phone07', transport='192.0.2.7:5555', stamp='2026-12-04T14:00:05Z')
        self.assertEqual(self.keeper.totals(), {'attempts': 2, 'last_attempt_at': '2026-12-04T14:00:05Z'})
        self.assertTrue(self.keeper.release('Flip4', '192.0.2.4:5555'))
        self.assertEqual(self.put_back, [('192.0.2.4:5555', {'stay': '0', 'mode': '1', 'level': '77'})])
        self.assertFalse(self.keeper.release('Flip4', '192.0.2.4:5555'))        # nothing left to put back
        self.assertFalse(self.keeper.release('Pixel9Pro', '192.0.2.2:5555'))    # never touched
        self.assertEqual(self.keeper.totals()['attempts'], 1)

    def test_release_that_fails_keeps_the_old_settings(self):
        self.look(DARK)
        def broken(transport, old): raise OSError('gone')
        self.keeper._put_back = broken
        self.assertFalse(self.keeper.release('Flip4', '192.0.2.4:5555'))
        self.assertIn('Flip4', self.keeper.old)


if __name__ == '__main__':
    unittest.main()
