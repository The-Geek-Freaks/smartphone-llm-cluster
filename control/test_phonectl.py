import contextlib
import io
import subprocess
import unittest
from unittest.mock import patch
import phonectl

class Tests(unittest.TestCase):
    def test_serial_and_error(self):
        with patch.object(subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, 'ok', '')) as run:
            phonectl.adb(['shell', 'getprop'], 'host:5555')
            self.assertEqual(run.call_args.args[0], ['adb', '-s', 'host:5555', 'shell', 'getprop'])
        with self.assertRaises(ValueError): phonectl.adb(['devices'], 'x;reboot')
        with patch.object(subprocess, 'run', return_value=subprocess.CompletedProcess([], 1, '', 'offline')):
            with self.assertRaisesRegex(RuntimeError, 'offline'): phonectl.adb(['shell'], 'abc')
    def test_package_validation(self):
        for p in ['com.foo;reboot', 'com.distai.app', 'org.example.vpn', 'com.example.keyboard']:
            with self.subTest(p=p), self.assertRaises(ValueError): phonectl.validate_package(p)
    def test_stop(self):
        with patch.object(phonectl, 'adb', side_effect=['package:org.example.app', '', 'org.launcher/.Home', 'org.ime/.Keyboard', '']) as call, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(phonectl.main(['stop-app', '--serial', 'abc', '--package', 'org.example.app']), 0)
        self.assertEqual(call.call_args.args, (['shell', 'am', 'force-stop', '--user', '0', 'org.example.app'], 'abc'))
    def test_guards(self):
        for replies in [['package:org.example.app', 'package:org.example.app'], ['package:org.example.app', '', 'org.example.app/.Home', 'org.ime/.Keyboard'], ['package:org.example.app', '', 'unresolved', 'org.ime/.Keyboard']]:
            with self.subTest(replies=replies), patch.object(phonectl, 'adb', side_effect=replies):
                with self.assertRaises((ValueError, RuntimeError)): phonectl.check_stop('abc', 'org.example.app')
    def test_optional_error(self):
        with patch.object(phonectl, 'adb', side_effect=RuntimeError('offline')):
            self.assertEqual(phonectl.inspect('abc')['thermal'], {'error': 'offline'})
    def test_inspect_cli_fails_on_mandatory_errors(self):
        with patch.object(phonectl, 'adb', side_effect=RuntimeError('offline')), contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(phonectl.main(['inspect', '--serial', 'abc']), 1)
            self.assertIn('offline', output.getvalue())
    def test_inspect_cli_allows_optional_failure(self):
        def query(args, serial, timeout=20):
            if 'thermalservice' in args: raise RuntimeError('unsupported')
            return 'available'
        with patch.object(phonectl, 'adb', side_effect=query), contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(phonectl.main(['inspect', '--serial', 'abc']), 0)
            self.assertIn('unsupported', output.getvalue())
if __name__ == '__main__': unittest.main()

