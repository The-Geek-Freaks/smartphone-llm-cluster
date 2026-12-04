"""Keeps the phones in the state in which Android gives the cluster app its full speed:
screen on and the app in front.

Measured 04.12.2026 on the OnePlus 8 Pro with the same model and thread settings: 51 tokens
per second with the screen off (middle cores capped at 1.48 instead of 2.42 GHz), 61 with the
screen on, 130 with the screen on and the app in front (all four fast cores in use). A model
loaded with the app in front and then left with a dark screen can lose its fastest core and
end up with two threads on one core.
"""
import re
import subprocess
import threading
import time

APP = 'com.distai.app'
PAUSE_SECONDS = 120      # shortest time between two attempts on the same phone
GIVE_UP_AFTER = 3        # attempts in a row that did not bring the app to the front
REST_SECONDS = 1800      # how long such a phone is then left alone
HELD = ('busy', 'uncertain')
# A foldable reports one focus line per display (Flip4: cover screen null, main screen the app): read them all.
READ_COMMAND = "dumpsys power | grep -m1 -o 'mWakefulness=[A-Za-z]*'; dumpsys window | grep mCurrentFocus | head -4"
OLD_COMMAND = 'echo stay=$(settings get global stay_on_while_plugged_in) mode=$(settings get system screen_brightness_mode) level=$(settings get system screen_brightness)'
# The notification shade is collapsed first: when it is open it keeps the window focus and the app,
# although resumed, never counts as in front (OnePlus 8 Pro, 04.12.2026).
FRONT_COMMAND = ('svc power stayon true; input keyevent KEYCODE_WAKEUP; sleep 1; wm dismiss-keyguard; cmd statusbar collapse 2>/dev/null; '
                 'settings put system screen_brightness_mode 0 2>/dev/null; settings put system screen_brightness 1 2>/dev/null; '
                 'a=$(cmd package resolve-activity --brief ' + APP + ' 2>/dev/null | tail -1); '
                 'case "$a" in */*) am start -n "$a" >/dev/null 2>&1;; *) monkey -p ' + APP + ' -c android.intent.category.LAUNCHER 1 >/dev/null 2>&1;; esac; echo done')


def parse_front(text):
    """{'awake', 'app_in_front'} from the output of READ_COMMAND, None without a wakefulness line."""
    if not isinstance(text, str):
        return None
    awake = re.search(r'mWakefulness=([A-Za-z]+)', text)
    if not awake:
        return None
    focused = re.findall(r'mCurrentFocus=[^\r\n]*?([A-Za-z0-9_.]+)/[A-Za-z0-9_.$]+\}', text)
    return {'awake': awake.group(1) == 'Awake', 'app_in_front': APP in focused}


def parse_old(text):
    """The three settings bring_to_front changes, as they were: {'stay', 'mode', 'level'} of digit strings, missing ones left out."""
    out = {}
    for key, value in re.findall(r'\b(stay|mode|level)=(\S+)', text if isinstance(text, str) else ''):
        if value.isdigit():
            out[key] = value
    return out


def _shell(transport, script, timeout):
    return subprocess.run(['adb', '-s', transport, 'shell', script], capture_output=True, timeout=timeout, check=False)


def read_old(transport, timeout=6):
    return parse_old(_shell(transport, OLD_COMMAND, timeout).stdout.decode('utf-8', 'replace'))


def bring_to_front(transport, timeout=20):
    """Screen on and kept on while charging, lowest brightness, keyguard dismissed, cluster app in front."""
    result = _shell(transport, FRONT_COMMAND, timeout)
    return result.returncode == 0 and b'done' in result.stdout


def restore(transport, old, timeout=15):
    """Puts back what bring_to_front changed and lets the screen go dark again."""
    old = old if isinstance(old, dict) else {}
    parts = ['settings put global stay_on_while_plugged_in ' + (old['stay'] if str(old.get('stay', '')).isdigit() else '0')]
    for key, name in (('mode', 'screen_brightness_mode'), ('level', 'screen_brightness')):
        if str(old.get(key, '')).isdigit():
            parts.append('settings put system ' + name + ' ' + old[key] + ' 2>/dev/null')
    parts.append('input keyevent KEYCODE_HOME; input keyevent KEYCODE_SLEEP; echo done')
    result = _shell(transport, '; '.join(parts), timeout)
    return result.returncode == 0 and b'done' in result.stdout


class FrontKeeper:
    """Decides per phone when to bring the app to the front again, and remembers what it changed."""

    def __init__(self, bring=bring_to_front, read=read_old, put_back=restore, clock=time.monotonic):
        self._bring, self._read, self._put_back, self._clock = bring, read, put_back, clock
        self._lock = threading.Lock()
        self._last = {}
        self._streak = {}
        self._rest_until = {}
        self._records = {}
        self.old = {}        # device id -> settings as found before the first change; the caller may persist this

    def totals(self):
        with self._lock:
            records = list(self._records.values())
        stamps = [r['last_attempt_at'] for r in records if r['last_attempt_at']]
        return {'attempts': sum(r['attempts'] for r in records), 'last_attempt_at': max(stamps) if stamps else None}

    def records(self):
        """Every phone's record, for the page."""
        with self._lock:
            return {name: dict(record) for name, record in self._records.items()}

    def observe(self, device_id, transport, front, app_running, reservation_state, stamp, enabled=True, force=False):
        """One look at one phone. front is the parsed reading or None. Returns a copy of the phone's
        record {'state': 'front'|'behind'|'resting', 'attempts', 'last_attempt_at', 'last_result'} or None.
        force skips the pause between attempts and a rest: a model is about to be loaded on the phone."""
        usable = isinstance(front, dict) and isinstance(transport, str) and bool(transport)
        with self._lock:
            record = self._records.get(device_id)
            if not usable or not app_running or not enabled or reservation_state in HELD:
                return dict(record) if record else None
            if front.get('awake') is True and front.get('app_in_front') is True:
                self._streak[device_id] = 0
                self._rest_until.pop(device_id, None)
                if record:
                    record['state'] = 'front'
                return dict(record) if record else None
            now = self._clock()
            if not force and self._rest_until.get(device_id, 0) > now:
                if record:
                    record['state'] = 'resting'
                return dict(record) if record else None
            last = self._last.get(device_id)
            if not force and last is not None and now - last < PAUSE_SECONDS:
                return dict(record) if record else None
            self._last[device_id] = now
            first = device_id not in self.old
        if first:
            try:
                found = self._read(transport)
            except (OSError, subprocess.SubprocessError):
                found = {}
            with self._lock:
                self.old.setdefault(device_id, found if isinstance(found, dict) else {})
        try:
            sent = bool(self._bring(transport))
        except (OSError, subprocess.SubprocessError):
            sent = False
        with self._lock:
            record = self._records.setdefault(device_id, {'state': 'behind', 'attempts': 0, 'last_attempt_at': None, 'last_result': None})
            record['attempts'] += 1
            record['last_attempt_at'] = stamp
            record['last_result'] = 'sent' if sent else 'failed'
            self._streak[device_id] = self._streak.get(device_id, 0) + 1
            if self._streak[device_id] >= GIVE_UP_AFTER:
                self._rest_until[device_id] = self._clock() + REST_SECONDS
                self._streak[device_id] = 0
                record['state'] = 'resting'
            else:
                record['state'] = 'behind'
            return dict(record)

    def release(self, device_id, transport):
        """The operator switched the rule off: put the phone's settings back. True when something was put back."""
        with self._lock:
            old = self.old.pop(device_id, None)
            self._records.pop(device_id, None); self._streak.pop(device_id, None); self._rest_until.pop(device_id, None); self._last.pop(device_id, None)
        if old is None or not isinstance(transport, str) or not transport:
            return False
        try:
            return bool(self._put_back(transport, old))
        except (OSError, subprocess.SubprocessError):
            with self._lock:
                self.old.setdefault(device_id, old)
            return False
