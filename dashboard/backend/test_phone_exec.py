import subprocess
import types
import unittest

import phone_exec as px


class FakeAdb:
    """Stands in for subprocess.run: one phone per transport, answers by command text."""

    def __init__(self):
        self.devices = {'10.0.0.5:5555': 'device', '10.0.0.6:5555': 'offline'}
        self.identity = {'10.0.0.5:5555': ('SER1', 'ModelA')}
        self.calls = []
        self.answers = {}
        self.fail = None

    def __call__(self, argv, input=None, capture_output=True, timeout=None, check=False):
        self.calls.append((argv, input, timeout))
        if self.fail:
            raise self.fail
        if argv[1] == 'devices':
            body = 'List of devices attached\n' + ''.join(f'{t}\t{s}\n' for t, s in self.devices.items())
            return types.SimpleNamespace(returncode=0, stdout=body.encode(), stderr=b'')
        transport, rest = argv[2], argv[3:]
        if rest[0] == 'shell' and rest[1].startswith('getprop ro.serialno'):
            serial, model = self.identity.get(transport, ('', ''))
            return types.SimpleNamespace(returncode=0, stdout=f'{serial}\n\n{model}\n'.encode(), stderr=b'')
        key = ' '.join(rest)
        for prefix, answer in self.answers.items():
            if key.startswith(prefix):
                code, out = answer
                return types.SimpleNamespace(returncode=code, stdout=out.encode(), stderr=b'')
        return types.SimpleNamespace(returncode=0, stdout=b'', stderr=b'')


def registry(slots=None, identities=None):
    slots = {'A': '10.0.0.5:5555', 'B': '10.0.0.6:5555', 'C': None} if slots is None else slots
    identities = {'A': {'serial': 'SER1', 'model': 'ModelA'}, 'B': {'serial': 'SER2', 'model': 'ModelB'}} if identities is None else identities
    return types.SimpleNamespace(read=lambda: slots, identities=lambda: identities)


def phones(adb=None, never=(), clock=None):
    adb = adb or FakeAdb()
    return px.Phones(registry(), run=adb, never_wake=lambda: set(never), clock=clock or (lambda: 100.0)), adb


class Refusal(unittest.TestCase):
    def test_restart_and_link_cutting_commands_are_refused_on_every_phone(self):
        for command in ('reboot', 'reboot bootloader', '/system/bin/reboot', 'ls; reboot', 'true && shutdown', "sh -c 'reboot'",
                        'svc power reboot', 'svc power shutdown', 'setprop sys.powerctl reboot', 'svc wifi disable',
                        'cmd wifi set-wifi-enabled disabled', 'settings put global adb_enabled 0',
                        'settings put global adb_wifi_enabled 0', 'settings put global airplane_mode_on 1',
                        'cmd connectivity airplane-mode enable', 'setprop service.adb.tcp.port -1', 'stop adbd',
                        'pm uninstall com.android.shell', 'pm disable-user --user 0 com.android.shell'):
            self.assertEqual(px.refusal(command), 'would_restart_or_cut_remote_access', command)

    def test_reading_about_restarts_is_not_refused(self):
        for command in ('logcat -d | grep reboot', 'getprop sys.boot.reason', 'echo reboot', 'cat /proc/uptime',
                        'settings get global adb_enabled', 'settings put global adb_enabled 1', 'dumpsys power | grep -i wakeup',
                        'svc wifi enable', 'ls /data/local/tmp'):
            self.assertIsNone(px.refusal(command, never_wake=True), command)

    def test_screen_on_commands_are_refused_only_for_never_wake_phones(self):
        for command in ('input keyevent KEYCODE_WAKEUP', 'input keyevent WAKEUP', 'input keyevent 224', 'input keyevent 26',
                        'input keyevent KEYCODE_POWER', 'input keyevent --longpress 26', 'svc power stayon true',
                        'cmd power wakeup', 'wm dismiss-keyguard'):
            self.assertEqual(px.refusal(command, never_wake=True), 'screen_must_stay_off', command)
            self.assertIsNone(px.refusal(command, never_wake=False), command)

    def test_empty_and_oversized_commands(self):
        self.assertEqual(px.refusal(''), 'empty_command')
        self.assertEqual(px.refusal('   '), 'empty_command')
        self.assertEqual(px.refusal(None), 'empty_command')
        self.assertEqual(px.refusal('x' * (px.MAX_COMMAND + 1)), 'command_too_long')


class Resolution(unittest.TestCase):
    def test_transport_needs_known_enrolled_attached_matching_phone(self):
        p, adb = phones()
        self.assertEqual(p.transport('A'), '10.0.0.5:5555')
        for name, code in (('nope', 'unknown_device'), ('../x', 'unknown_device'), (5, 'unknown_device'), ('C', 'not_enrolled'), ('B', 'offline')):
            with self.assertRaises(px.ExecError) as caught:
                p.transport(name)
            self.assertEqual(caught.exception.code, code)

    def test_identity_is_checked_and_a_swapped_phone_is_refused(self):
        p, adb = phones()
        adb.identity['10.0.0.5:5555'] = ('OTHER', 'ModelA')
        with self.assertRaises(px.ExecError) as caught:
            p.transport('A')
        self.assertEqual(caught.exception.code, 'identity_mismatch')

    def test_identity_falls_back_to_boot_serial_and_is_cached_for_a_while(self):
        ticks = [100.0]
        adb = FakeAdb()

        def run(argv, **kw):
            if argv[1] != 'devices' and argv[3] == 'shell' and argv[4].startswith('getprop ro.serialno'):
                adb.calls.append((argv, None, None))
                return types.SimpleNamespace(returncode=0, stdout=b'unknown\nSER1\nModelA\n', stderr=b'')
            return adb(argv, **kw)
        p = px.Phones(registry(), run=run, clock=lambda: ticks[0])
        self.assertEqual(p.transport('A'), '10.0.0.5:5555')
        asked = sum(1 for c in adb.calls if c[0][1] != 'devices')
        ticks[0] += 10
        p.transport('A')
        self.assertEqual(sum(1 for c in adb.calls if c[0][1] != 'devices'), asked)
        ticks[0] += px.IDENTITY_SECONDS
        p.transport('A')
        self.assertEqual(sum(1 for c in adb.calls if c[0][1] != 'devices'), asked + 1)

    def test_state_and_host(self):
        p, adb = phones()
        self.assertEqual((p.state('A'), p.state('B'), p.state('C'), p.state('zzz')), ('online', 'offline', 'empty', 'empty'))
        self.assertEqual(p.host('A'), '10.0.0.5')

    def test_adb_trouble_becomes_exec_error(self):
        adb = FakeAdb()
        p, _ = phones(adb)
        p.transport('A')
        adb.fail = subprocess.TimeoutExpired('adb', 1)
        with self.assertRaises(px.ExecError) as caught:
            p.sh('A', 'true')
        self.assertEqual(caught.exception.code, 'timeout')
        adb.fail = OSError('gone')
        with self.assertRaises(px.ExecError) as caught:
            p.sh('A', 'true')
        self.assertEqual(caught.exception.code, 'adb_failed')

    def test_unreadable_never_wake_list_protects_every_phone(self):
        def broken():
            raise OSError('no file')
        p = px.Phones(registry(), run=FakeAdb(), never_wake=broken)
        self.assertTrue(p.never_wake('A'))


class Commands(unittest.TestCase):
    def test_shell_returns_exit_code_and_output_and_script_goes_through_stdin(self):
        p, adb = phones()
        adb.answers['shell echo hi'] = (3, 'hi\r\n')
        self.assertEqual(p.sh('A', 'echo hi'), {'exit': 3, 'output': 'hi\n', 'truncated': False})
        p.script('A', 'echo one\necho two\n')
        argv, stdin, _ = adb.calls[-1]
        self.assertEqual(argv[3:], ['shell', 'sh'])
        self.assertEqual(stdin, b'echo one\necho two\n')

    def test_output_is_cut_at_the_limit(self):
        p, adb = phones()
        adb.answers['shell big'] = (0, 'x' * 100)
        out = p.sh('A', 'big', limit=10)
        self.assertEqual((len(out['output']), out['truncated']), (10, True))

    def test_agent_shell_applies_the_rules_before_anything_is_sent(self):
        p, adb = phones(never=('A',))
        sent = len(adb.calls)
        for command, reason in (('reboot', 'would_restart_or_cut_remote_access'), ('input keyevent 224', 'screen_must_stay_off')):
            with self.assertRaises(px.ExecError) as caught:
                p.agent_shell('A', command)
            self.assertEqual((caught.exception.code, caught.exception.detail), ('refused', reason))
        with self.assertRaises(px.ExecError) as caught:
            p.agent_shell('A', 'true', timeout=301)
        self.assertEqual(caught.exception.detail, 'timeout_out_of_range')
        self.assertEqual(len(adb.calls), sent)
        adb.answers['shell id'] = (0, 'uid=2000(shell)\n')
        self.assertEqual(p.agent_shell('A', 'id')['output'], 'uid=2000(shell)\n')

    def test_info_parses_what_the_phone_printed_and_tolerates_gaps(self):
        p, adb = phones()
        adb.answers['shell sh'] = (0, 'model=ModelA\nsdk=33\nrelease=13\nabi=arm64-v8a\nmem_total_kb=8000000\nmem_available_kb=2000000\nbattery=81\nbattery_temp=312\ndata_free_kb=1000\nuptime_s=77\n')
        info = p.info('A')
        self.assertEqual((info['model'], info['sdk'], info['android'], info['abi']), ('ModelA', 33, '13', 'arm64-v8a'))
        self.assertEqual((info['memory_total_bytes'], info['memory_available_bytes']), (8000000 * 1024, 2000000 * 1024))
        self.assertEqual((info['battery_percent'], info['battery_temperature_c'], info['storage_free_bytes'], info['uptime_seconds']), (81, 31.2, 1024000, 77))
        adb.answers['shell sh'] = (0, 'model=\nnonsense\n')
        info = p.info('A')
        self.assertIsNone(info['model'])
        self.assertIsNone(info['battery_temperature_c'])

    def test_packages_install_uninstall(self):
        p, adb = phones()
        adb.answers['shell pm list packages -3'] = (0, 'package:b.app\npackage:a.app\n')
        self.assertEqual(p.packages('A'), ['a.app', 'b.app'])
        adb.answers['install -r'] = (0, 'Performing Streamed Install\nSuccess\n')
        self.assertIn('Success', p.install('A', '/tmp/x.apk'))
        adb.answers['install -r'] = (0, 'Failure [INSTALL_FAILED_OLDER_SDK]\n')
        with self.assertRaises(px.ExecError) as caught:
            p.install('A', '/tmp/x.apk')
        self.assertEqual(caught.exception.code, 'install_failed')
        adb.answers['uninstall a.app'] = (0, 'Success\n')
        p.uninstall('A', 'a.app')
        with self.assertRaises(px.ExecError):
            p.uninstall('A', 'not a package; rm -rf /')

    def test_app_start_stop_and_never_wake(self):
        p, adb = phones(never=('A',))
        with self.assertRaises(px.ExecError) as caught:
            p.start_app('A', 'a.app')
        self.assertEqual(caught.exception.detail, 'screen_must_stay_off')
        p.start_app('A', 'a.app', 'a.app/.Svc', service=True)
        self.assertIn('start-foreground-service -n a.app/.Svc', adb.calls[-1][0][4])
        with self.assertRaises(px.ExecError) as caught:
            p.start_app('A', 'a.app', 'other.app/.Svc', service=True)
        self.assertEqual(caught.exception.detail, 'invalid_component')
        q, adb2 = phones()
        q.start_app('A', 'a.app')
        self.assertIn('monkey -p a.app', adb2.calls[-1][0][4])
        q.start_app('A', 'a.app', 'a.app/.Main')
        self.assertEqual(adb2.calls[-1][0][4], 'am start -n a.app/.Main')
        q.stop_app('A', 'a.app')
        self.assertEqual(adb2.calls[-1][0][4], 'am force-stop a.app')
        adb2.answers['shell pidof a.app'] = (1, '')
        self.assertFalse(q.app_running('A', 'a.app'))
        adb2.answers['shell pm path a.app'] = (0, 'package:/data/app/a/base.apk\n')
        self.assertTrue(q.app_installed('A', 'a.app'))

    def test_screen_and_logcat_bounds(self):
        p, adb = phones(never=('A',))
        with self.assertRaises(px.ExecError):
            p.screen('A', True)
        p.screen('A', False)
        self.assertEqual(adb.calls[-1][0][4], 'input keyevent KEYCODE_SLEEP')
        with self.assertRaises(px.ExecError):
            p.logcat('A', 5000)
        p.logcat('A', 50)
        self.assertEqual(adb.calls[-1][0][4], 'logcat -d -t 50')

    def test_push_and_pull_report_failures(self):
        p, adb = phones()
        adb.answers['push'] = (1, 'adb: error: failed to copy')
        with self.assertRaises(px.ExecError) as caught:
            p.push('A', '/tmp/a', '/data/local/tmp/a')
        self.assertEqual(caught.exception.code, 'push_failed')
        adb.answers['pull'] = (0, '1 file pulled')
        p.pull('A', '/data/local/tmp/a', '/tmp/a')


if __name__ == '__main__':
    unittest.main()
