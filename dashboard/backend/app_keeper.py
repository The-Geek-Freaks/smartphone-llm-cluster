"""Keeps the cluster app on the phones running.

A phone that answers adb but whose app has stopped answering is told to start its worker
service again. Seen 04.12.2026: the app on one phone had been stopped for hours and nothing
noticed, because the phone itself still counted as online.
"""
import subprocess
import threading
import time

MISSES_BEFORE_START = 3   # collection passes in a row without an answer from the app
PAUSE_SECONDS = 300       # shortest time between two starts on the same phone
START_COMMAND = ('am', 'start-foreground-service', '--user', '0', '-n', 'com.distai.app/.NodeService', '-a', 'worker_restore')
HELD = ('busy', 'uncertain')  # reservation states in which somebody else is working on the phone


def start_worker(transport, timeout=10):
    """Asks the phone to start the app's worker service. True when adb reports no error."""
    result = subprocess.run(['adb', '-s', transport, 'shell', *START_COMMAND], capture_output=True, timeout=timeout, check=False)
    text = (result.stdout + result.stderr).decode('utf-8', 'replace')
    return result.returncode == 0 and 'Error' not in text


class AppKeeper:
    """Counts passes without an answer from the app per phone and starts the worker when due."""

    def __init__(self, start=start_worker, clock=time.monotonic):
        self._start = start
        self._clock = clock
        self._lock = threading.Lock()
        self._misses = {}
        self._last_try = {}
        self._records = {}

    def totals(self):
        """Starts sent to all phones since the service began, and the time of the latest one."""
        with self._lock:
            records = list(self._records.values())
        stamps = [r['last_attempt_at'] for r in records if r['last_attempt_at']]
        return {'attempts': sum(r['attempts'] for r in records), 'last_attempt_at': max(stamps) if stamps else None}

    def observe(self, device_id, transport, connectivity, reservation_state, stamp, enabled=True):
        """One collection pass for one phone.

        connectivity is the phone's collected state ('adb' and 'distai' keys), stamp the
        pass's time as text. Returns a copy of the phone's record (attempts, last_attempt_at,
        last_result, recovered_at) or None when the app never had to be started. With enabled
        False (the operator switched self-healing off) the phone is watched but not touched.
        """
        connectivity = connectivity if isinstance(connectivity, dict) else {}
        adb, app = connectivity.get('adb'), connectivity.get('distai')
        with self._lock:
            record = self._records.get(device_id)
            if app == 'online':
                self._misses[device_id] = 0
                if record and record['last_result'] == 'sent' and record['recovered_at'] is None:
                    record['recovered_at'] = stamp
                return dict(record) if record else None
            if not enabled or adb != 'online' or app != 'offline' or reservation_state in HELD or not isinstance(transport, str) or not transport:
                self._misses[device_id] = 0
                return dict(record) if record else None
            self._misses[device_id] = self._misses.get(device_id, 0) + 1
            last = self._last_try.get(device_id)
            due = self._misses[device_id] >= MISSES_BEFORE_START and (last is None or self._clock() - last >= PAUSE_SECONDS)
            if not due:
                return dict(record) if record else None
            self._last_try[device_id] = self._clock()
        try:
            sent = bool(self._start(transport))
        except (OSError, subprocess.SubprocessError):
            sent = False
        with self._lock:
            record = self._records.setdefault(device_id, {'attempts': 0, 'last_attempt_at': None, 'last_result': None, 'recovered_at': None})
            record['attempts'] += 1
            record['last_attempt_at'] = stamp
            record['last_result'] = 'sent' if sent else 'failed'
            record['recovered_at'] = None
            return dict(record)
