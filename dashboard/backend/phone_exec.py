"""Phone-side primitives over adb, shared by the agent API and the services on the phones.

A phone is addressed by its fleet slot name. The name resolves to an adb transport through
the fleet registry, and a transport is used only after the phone behind it has shown the
enrolled serial and model. Nothing here knows about models or the dashboard.

Two rules sit in front of every command an agent sends:
  * a phone on the never-wake list never gets a command that turns its screen on
    (the Pixel's panel is defective and lights up full white);
  * no command may restart a phone or cut the wireless adb link it arrives on. A phone
    that restarts comes back without wireless debugging, and nobody can reach it remotely.
Both are protection against accidents, not access control: the text of a command is matched,
nothing more.
"""
import re
import subprocess
import threading
import time

BASE = '/data/local/tmp/cluster'
NAME = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,63}')
PACKAGE = re.compile(r'[A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z0-9_]+)+')
COMPONENT = re.compile(r'[A-Za-z][A-Za-z0-9_.]*/[A-Za-z0-9_.$]+')
MAX_OUTPUT = 262144
MAX_COMMAND = 3000
IDENTITY_SECONDS = 300
ATTACHED_SECONDS = 3

WAKE = re.compile(r'keyevent\s+(?:--longpress\s+)?(?:KEYCODE_)?(?:WAKEUP|POWER|224|26)\b|svc\s+power\s+stayon'
                  r'|cmd\s+power\s+wakeup|wm\s+dismiss-keyguard', re.I)
# A command word at the start of a command: after the beginning, a separator or "sh -c".
_AT_COMMAND = r'''(?:^|[;&|(`]|\bsh\s+-c\s+['"]?)\s*(?:/system/bin/)?'''
CUT = re.compile(_AT_COMMAND + r'(?:reboot|shutdown)\b'
                 r'|svc\s+power\s+(?:reboot|shutdown)|setprop\s+sys\.powerctl'
                 r'|svc\s+wifi\s+disable|cmd\s+wifi\s+set-wifi-enabled\s+disabled'
                 r'|\b(?:adb_enabled|adb_wifi_enabled)\s+0\b|\bairplane_mode_on\s+1\b'
                 r'|cmd\s+connectivity\s+airplane-mode\s+enable'
                 r'|setprop\s+(?:persist\.)?(?:service\.)?adb\.tcp\.port|\bstop\s+adbd\b'
                 r'|pm\s+(?:uninstall|disable(?:-user)?)\s+(?:--user\s+\d+\s+)?com\.android\.shell\b', re.I)

INFO_SCRIPT = '''echo model=$(getprop ro.product.model)
echo sdk=$(getprop ro.build.version.sdk)
echo release=$(getprop ro.build.version.release)
echo abi=$(getprop ro.product.cpu.abi)
awk '/^MemTotal:/{print "mem_total_kb=" $2} /^MemAvailable:/{print "mem_available_kb=" $2}' /proc/meminfo
dumpsys battery 2>/dev/null | awk -F': ' '/^ *level:/{print "battery=" $2} /^ *temperature:/{print "battery_temp=" $2} /^ *status:/{print "battery_status=" $2}'
df -k /data 2>/dev/null | awk 'END{print "data_free_kb=" $4}'
echo uptime_s=$(cut -d. -f1 /proc/uptime)
'''


class ExecError(RuntimeError):
    """A phone could not be used. `code` is a short machine word; str() is the same word."""

    def __init__(self, code, detail=''):
        super().__init__(code)
        self.code = code
        self.detail = detail


def refusal(command, never_wake=False):
    """Why a shell command is not sent, or None."""
    if not isinstance(command, str) or not command.strip():
        return 'empty_command'
    if len(command) > MAX_COMMAND:
        return 'command_too_long'
    if CUT.search(command):
        return 'would_restart_or_cut_remote_access'
    if never_wake and WAKE.search(command):
        return 'screen_must_stay_off'
    return None


def text(data, limit=MAX_OUTPUT):
    """Bytes from a phone as text, cut to `limit` bytes. Returns (text, truncated)."""
    cut = len(data) > limit
    return data[:limit].decode('utf-8', 'replace').replace('\r\n', '\n'), cut


class Phones:
    """Name to transport, identity check and the adb calls built on them."""

    def __init__(self, registry, adb='adb', never_wake=None, run=subprocess.run, clock=time.monotonic):
        self.registry = registry
        self.executable = adb
        self._never_wake = never_wake or (lambda: set())
        self._run = run
        self._clock = clock
        self._lock = threading.Lock()
        self._identity = {}       # (name, transport) -> monotonic time of the last match
        self._attached = (None, {})

    # ---- who is there -------------------------------------------------------------------

    def slots(self):
        return dict(self.registry.read())

    def never_wake(self, name):
        try:
            return name in set(self._never_wake())
        except (OSError, ValueError, TypeError):
            return True      # an unreadable list protects every phone

    def attached(self, fresh=False):
        """Transport to adb state ('device', 'offline', 'unauthorized'), a few seconds old at most."""
        now = self._clock()
        with self._lock:
            stamp, known = self._attached
            if not fresh and stamp is not None and now - stamp < ATTACHED_SECONDS:
                return dict(known)
        try:
            result = self._run([self.executable, 'devices'], capture_output=True, timeout=10, check=False)
        except (OSError, subprocess.SubprocessError) as exc:
            raise ExecError('adb_failed', type(exc).__name__) from exc
        known = {}
        for line in result.stdout.decode('utf-8', 'replace').splitlines()[1:]:
            parts = line.split()
            if len(parts) >= 2:
                known[parts[0]] = parts[1]
        with self._lock:
            self._attached = (now, known)
        return dict(known)

    def state(self, name):
        """'online', 'offline' or 'empty' (slot without a phone), without talking to the phone."""
        transport = self.slots().get(name)
        if not transport:
            return 'empty'
        return 'online' if self.attached().get(transport) == 'device' else 'offline'

    def transport(self, name):
        """The adb transport of an enrolled, attached phone whose identity matches."""
        if not isinstance(name, str) or not NAME.fullmatch(name):
            raise ExecError('unknown_device')
        slots = self.slots()
        if name not in slots:
            raise ExecError('unknown_device')
        transport = slots[name]
        if not transport:
            raise ExecError('not_enrolled')
        if self.attached().get(transport) != 'device':
            raise ExecError('offline')
        now = self._clock()
        with self._lock:
            seen = self._identity.get((name, transport))
        if seen is not None and now - seen < IDENTITY_SECONDS:
            return transport
        expected = self.registry.identities().get(name) or {}
        result = self._adb(transport, ['shell', 'getprop ro.serialno; getprop ro.boot.serialno; getprop ro.product.model'], 10)
        lines = [x.strip() for x in result.stdout.decode('utf-8', 'replace').splitlines()]
        lines += [''] * (3 - len(lines))
        serial = lines[0] if lines[0] and lines[0].lower() not in ('unknown', 'null', 'none') else lines[1]
        if result.returncode or not expected.get('serial') or serial != expected.get('serial') or lines[2] != expected.get('model'):
            raise ExecError('identity_mismatch')
        with self._lock:
            self._identity[(name, transport)] = now
        return transport

    def host(self, name):
        """The phone's address on the wireless network, taken from its adb transport."""
        transport = self.transport(name)
        host = transport.rsplit(':', 1)[0]
        if not re.fullmatch(r'\d{1,3}(?:\.\d{1,3}){3}', host):
            raise ExecError('no_network_address')
        return host

    # ---- adb ----------------------------------------------------------------------------

    def _adb(self, transport, args, timeout, stdin=None):
        try:
            return self._run([self.executable, '-s', transport, *args], input=stdin, capture_output=True, timeout=timeout, check=False)
        except subprocess.TimeoutExpired as exc:
            raise ExecError('timeout') from exc
        except (OSError, subprocess.SubprocessError) as exc:
            raise ExecError('adb_failed', type(exc).__name__) from exc

    def adb(self, name, args, timeout=30, stdin=None):
        return self._adb(self.transport(name), list(args), timeout, stdin)

    def sh(self, name, command, timeout=30, limit=MAX_OUTPUT):
        """One shell command line on the phone. Returns exit code and combined output."""
        result = self.adb(name, ['shell', command], timeout)
        output, cut = text(result.stdout + result.stderr, limit)
        return {'exit': result.returncode, 'output': output, 'truncated': cut}

    def script(self, name, source, timeout=60, limit=MAX_OUTPUT):
        """A script of any length, fed to the phone's shell on standard input.

        Commands inside that read standard input would eat the rest of the script: give
        them `< /dev/null`. A command left running in the background must have all three
        of its streams redirected and must be a simple command (`cmd > log 2>&1 < /dev/null &`),
        otherwise adb waits for it and this call ends in a timeout.
        """
        result = self.adb(name, ['shell', 'sh'], timeout, source.encode())
        output, cut = text(result.stdout + result.stderr, limit)
        return {'exit': result.returncode, 'output': output, 'truncated': cut}

    def agent_shell(self, name, command, timeout=30):
        """A command sent by an agent: the two rules first, then `sh`."""
        reason = refusal(command, self.never_wake(name))
        if reason:
            raise ExecError('refused', reason)
        if type(timeout) is not int or not 1 <= timeout <= 300:
            raise ExecError('refused', 'timeout_out_of_range')
        return self.sh(name, command, timeout)

    def push(self, name, local, remote, timeout=900):
        result = self.adb(name, ['push', str(local), remote], timeout)
        if result.returncode:
            raise ExecError('push_failed', text(result.stderr + result.stdout, 400)[0].strip())

    def pull(self, name, remote, local, timeout=900):
        result = self.adb(name, ['pull', remote, str(local)], timeout)
        if result.returncode:
            raise ExecError('pull_failed', text(result.stderr + result.stdout, 400)[0].strip())

    # ---- what agents ask for ------------------------------------------------------------

    def info(self, name):
        """Model, Android version, memory, battery and free storage, read now."""
        out = self.script(name, INFO_SCRIPT, 20)
        raw = dict(line.split('=', 1) for line in out['output'].splitlines() if '=' in line)

        def number(key, scale=1):
            try:
                return int(float(raw[key]) * scale)
            except (KeyError, ValueError):
                return None
        temp = number('battery_temp')
        return {'id': name, 'model': raw.get('model') or None, 'android': raw.get('release') or None, 'sdk': number('sdk'),
                'abi': raw.get('abi') or None, 'memory_total_bytes': number('mem_total_kb', 1024),
                'memory_available_bytes': number('mem_available_kb', 1024), 'battery_percent': number('battery'),
                'battery_temperature_c': round(temp / 10, 1) if temp is not None else None,
                'storage_free_bytes': number('data_free_kb', 1024), 'uptime_seconds': number('uptime_s'),
                'never_wake': self.never_wake(name)}

    def packages(self, name, everything=False):
        out = self.sh(name, 'pm list packages' + ('' if everything else ' -3'), 30)
        if out['exit']:
            raise ExecError('adb_failed', out['output'][:200])
        return sorted(line[8:].strip() for line in out['output'].splitlines() if line.startswith('package:'))

    def install(self, name, apk, timeout=900):
        result = self.adb(name, ['install', '-r', str(apk)], timeout)
        output = text(result.stdout + result.stderr, 2000)[0].strip()
        if result.returncode or 'Success' not in output:
            raise ExecError('install_failed', output[-400:])
        return output[-200:]

    def uninstall(self, name, package):
        self._package(package)
        result = self.adb(name, ['uninstall', package], 120)
        output = text(result.stdout + result.stderr, 2000)[0].strip()
        if result.returncode or 'Success' not in output:
            raise ExecError('uninstall_failed', output[-400:])

    def start_app(self, name, package, component=None, service=False):
        """Start an app: its launcher activity, a named activity or a named service."""
        self._package(package)
        if component is not None and (not isinstance(component, str) or not COMPONENT.fullmatch(component) or component.split('/')[0] != package):
            raise ExecError('refused', 'invalid_component')
        if service:
            if not component:
                raise ExecError('refused', 'service_needs_component')
            command = 'am start-foreground-service -n ' + component + ' || am startservice -n ' + component
        elif self.never_wake(name):
            # An activity may switch the display on; this phone's display must stay dark.
            raise ExecError('refused', 'screen_must_stay_off')
        elif component:
            command = 'am start -n ' + component
        else:
            command = 'monkey -p ' + package + ' -c android.intent.category.LAUNCHER 1'
        out = self.sh(name, command, 30)
        if out['exit'] or 'Error' in out['output']:
            raise ExecError('start_failed', out['output'][-400:])

    def stop_app(self, name, package):
        self._package(package)
        out = self.sh(name, 'am force-stop ' + package, 30)
        if out['exit']:
            raise ExecError('stop_failed', out['output'][-400:])

    def app_running(self, name, package):
        self._package(package)
        return self.sh(name, 'pidof ' + package, 15)['exit'] == 0

    def app_installed(self, name, package):
        self._package(package)
        return self.sh(name, 'pm path ' + package, 15)['output'].startswith('package:')

    def logcat(self, name, lines=200):
        if type(lines) is not int or not 1 <= lines <= 2000:
            raise ExecError('refused', 'lines_out_of_range')
        return self.sh(name, 'logcat -d -t ' + str(lines), 30, limit=524288)

    def screen(self, name, on):
        if on and self.never_wake(name):
            raise ExecError('refused', 'screen_must_stay_off')
        out = self.sh(name, 'input keyevent ' + ('KEYCODE_WAKEUP' if on else 'KEYCODE_SLEEP'), 15)
        if out['exit']:
            raise ExecError('adb_failed', out['output'][-200:])

    @staticmethod
    def _package(package):
        if not isinstance(package, str) or not PACKAGE.fullmatch(package) or len(package) > 200:
            raise ExecError('refused', 'invalid_package')
