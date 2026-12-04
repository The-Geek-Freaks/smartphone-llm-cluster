"""ADB transport; shell commands are individually quoted for Android's shell."""
import shlex
import subprocess
from registry import valid_serial

class AdbError(RuntimeError): pass

class Adb:
    def __init__(self, executable='adb', timeout=30):
        self.executable, self.timeout = executable, timeout
    def run(self, args, serial=None):
        cmd = [self.executable]
        if serial: cmd += ['-s', valid_serial(serial)]
        cmd += list(args)
        try:
            result = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=self.timeout, check=False)
        except (OSError, subprocess.TimeoutExpired) as e:
            raise AdbError(f'ADB failed: {e}') from e
        if result.returncode:
            raise AdbError(f'ADB exit {result.returncode}: {result.stderr.decode("utf-8", "replace").strip()}')
        return result.stdout
    def shell(self, serial, args):
        if not args: raise ValueError('Shell requires arguments')
        return self.run(['shell', ' '.join(shlex.quote(str(x)) for x in args)], serial)
    def devices(self):
        lines = self.run(['devices']).decode('utf-8', 'replace').splitlines()[1:]
        devices = []
        for line in lines:
            parts = line.split()
            if len(parts) >= 2:
                devices.append({'serial': parts[0], 'state': parts[1]})
        return devices
