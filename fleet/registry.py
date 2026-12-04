"""Persistent registry and cross-process locks."""
import contextlib
import json
import os
import re
import tempfile
from pathlib import Path

NAME = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$')
SERIAL = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$')
DEFAULTS = ['Pixel9Pro', 'OnePlus8Pro', 'Flip4', 'LGV30', 'Blackview']

def valid_name(value):
    if not NAME.fullmatch(value) or value in ('.', '..'):
        raise ValueError('Invalid device name')
    return value

def valid_serial(value):
    if not SERIAL.fullmatch(value):
        raise ValueError('Invalid ADB serial')
    return value

@contextlib.contextmanager
def lock(path, timeout=30):
    path.parent.mkdir(parents=True, exist_ok=True)
    import time
    deadline = time.monotonic() + timeout
    with open(path, 'a+b') as f:
        if os.name == 'nt':
            import msvcrt
            if f.seek(0, 2) == 0:
                f.write(b'0'); f.flush()
            f.seek(0)
            # LK_LOCK has a fixed retry limit; use non-blocking retries indefinitely.
            import time
            while True:
                try:
                    msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1); break
                except OSError:
                    if time.monotonic() >= deadline: raise TimeoutError("Device or registry lock busy")
                    time.sleep(.1)
            try:
                yield
            finally:
                f.seek(0); msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            while True:
                try:
                    fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB); break
                except BlockingIOError:
                    if time.monotonic() >= deadline: raise TimeoutError('Device or registry lock busy')
                    time.sleep(.1)
            try:
                yield
            finally:
                fcntl.flock(f, fcntl.LOCK_UN)

class Registry:
    def __init__(self, path):
        self.path = Path(path).expanduser().resolve()
        self.root = self.path.parent
    def _read(self):
        if not self.path.exists():
            return {name: None for name in DEFAULTS}
        data = json.loads(self.path.read_text(encoding='utf-8'))
        if not isinstance(data, dict): raise ValueError('Invalid registry')
        for name, serial in data.items():
            valid_name(name)
            if serial is not None: valid_serial(serial)
        return data
    def read(self):
        with lock(self.root / '.registry.lock'): return self._read()
    def update(self, name, serial, create_only=False):
        valid_name(name)
        if serial is not None: valid_serial(serial)
        with lock(self.root / '.registry.lock'):
            data = self._read()
            if create_only and name in data: raise ValueError('Slot already exists')
            if serial and data.get(name) not in (None, serial): raise ValueError('Slot already enrolled; do not overwrite')
            if serial and any(s == serial and n != name for n, s in data.items()):
                raise ValueError('Serial is already enrolled in another slot')
            data[name] = serial
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=self.root, prefix='.registry-', suffix='.tmp')
            try:
                with os.fdopen(fd, 'w', encoding='utf-8') as f:
                    json.dump(data, f, indent=2); f.write('\n'); f.flush(); os.fsync(f.fileno())
                os.replace(tmp, self.path)
            finally:
                if os.path.exists(tmp): os.unlink(tmp)
    def identities(self):
        path = self.root / 'identities.json'
        if not path.exists(): return {}
        data = json.loads(path.read_text(encoding='utf-8'))
        if not isinstance(data, dict): raise ValueError('Invalid identity file')
        return data
    def _atomic_json(self, path, data):
        self.root.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.root, prefix='.identity-', suffix='.tmp')
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as f:
                json.dump(data, f, indent=2); f.write('\n'); f.flush(); os.fsync(f.fileno())
            os.replace(tmp, path)
        finally:
            if os.path.exists(tmp): os.unlink(tmp)
    def bind(self, name, transport, identity, rebind=False):
        valid_name(name); valid_serial(transport)
        if not identity.get('serial') or not identity.get('model'): raise ValueError('Missing physical identity')
        with lock(self.root / '.registry.lock'):
            data=self._read(); identities=self.identities()
            if name not in data: raise ValueError('Unknown slot; add it first')
            existing=identities.get(name)
            if rebind:
                if not data[name] or not existing: raise ValueError('Slot has no enrolled physical identity')
                if existing != identity: raise ValueError('Physical identity does not match enrolled device')
            else:
                if data[name] and data[name] != transport: raise ValueError('Slot already enrolled; use rebind')
                if existing and existing != identity: raise ValueError('Slot physical identity does not match')
            if any(n != name and v.get('serial') == identity['serial'] for n,v in identities.items()):
                raise ValueError('Physical device is already enrolled in another slot')
            if any(n != name and v == transport for n,v in data.items()): raise ValueError('Transport is already enrolled')
            if self.path.exists(): self._atomic_json(self.root / 'registry.backup.json',data)
            identities[name]=identity
            self._atomic_json(self.root / 'identities.json',identities)
            data[name]=transport
            self._atomic_json(self.path,data)
    def device_identity(self, name):
        with lock(self.root / '.registry.lock'):
            identity=self.identities().get(name)
            if not identity or not identity.get('serial'): raise ValueError('Missing physical identity; re-enroll this slot')
            return identity
    def device_lock(self, serial, timeout=30):
        import hashlib
        return lock(self.root / 'locks' / (hashlib.sha256(serial.encode()).hexdigest() + '.lock'), timeout=timeout)
    def lease_path(self, serial):
        import hashlib
        return self.root / 'leases' / (hashlib.sha256(serial.encode()).hexdigest() + '.json')
    def lease(self, serial):
        import time
        path = self.lease_path(serial)
        if not path.exists(): return None
        data = json.loads(path.read_text(encoding='utf-8'))
        if not data.get('uncertain', False) and data['expires'] <= time.time():
            path.unlink(); return None
        return data
    def claim(self, serial, actor, ttl, uncertain_reason=None):
        import time, secrets
        if not 1 <= ttl <= 86400: raise ValueError('TTL must be 1..86400 seconds')
        if uncertain_reason is not None and (not isinstance(uncertain_reason, str) or not uncertain_reason.strip() or len(uncertain_reason) > 500): raise ValueError('Reason must be nonempty and at most 500 characters')
        if self.lease(serial): raise ValueError('Device is already reserved')
        data = {'actor': actor, 'token': secrets.token_urlsafe(32), 'expires': time.time()+ttl}
        if uncertain_reason is not None: data.update(uncertain=True, reason=uncertain_reason)
        path = self.lease_path(serial); path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix='.lease-', suffix='.tmp')
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as f:
                json.dump(data, f); f.flush(); os.fsync(f.fileno())
            os.replace(tmp, path)
        finally:
            if os.path.exists(tmp): os.unlink(tmp)
        return data
    def require_lease(self, serial, actor, token):
        import hmac
        data = self.lease(serial)
        if data and (not token or not hmac.compare_digest(data['token'],token) or data['actor'] != actor):
            raise ValueError('Device is reserved; matching actor and token required')
        if token and not data: raise ValueError('Reservation expired or missing')
    def mark_uncertain(self, serial, actor, token, reason):
        """Pin a lease while completion is uncertain; caller holds device_lock."""
        if not isinstance(reason, str) or not reason.strip() or len(reason) > 500:
            raise ValueError('Reason must be nonempty and at most 500 characters')
        data = self.lease(serial)
        if not data or not token: raise ValueError('Reservation expired or missing')
        self.require_lease(serial, actor, token)
        data['uncertain'] = True
        data['reason'] = reason
        self._atomic_json(self.lease_path(serial), data)
    def release(self, serial, actor, token):
        data = self.lease(serial)
        if not data: raise ValueError('Reservation expired or missing')
        self.require_lease(serial, actor, token)
        if not token: raise ValueError('Reservation token required')
        self.lease_path(serial).unlink()
    def journal(self, actor, name, action, status):
        from datetime import datetime, timezone
        record = dict(timestamp=datetime.now(timezone.utc).isoformat(), actor=actor, device=name, action=action, status=status)
        with lock(self.root / '.journal.lock'):
            journal = self.root / 'journal.jsonl'
            if journal.exists() and journal.stat().st_size >= 5 * 1024 * 1024:
                os.replace(journal, self.root / 'journal.previous.jsonl')
            with open(journal, 'a', encoding='utf-8') as f:
                f.write(json.dumps(record) + '\n')

