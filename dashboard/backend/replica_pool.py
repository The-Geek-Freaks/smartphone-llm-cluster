"""Whole-model copies on several phones, owned by the dashboard.

A second owner next to the distributed-model controller (cluster_adapter): its own
state file, its own lease actor, never the same phone as the controller. Each copy is
a single-phone model instance of the phone app (llama-server on the phone's API port,
one request at a time), started and stopped over the phone's status port. A phone's
lease stays pinned whenever a stop is not confirmed, so nothing else plans on a phone
whose state is unclear.

Why not the app's own "replica" mode: it binds eight batch threads to the four fast
cores, which cost 3 to 7 seconds per request before the first token on four of six
phones (measured 04.12.2026). The single-phone start takes the thread settings from us.

Shell runner: on phones named by the caller the copy is not started by the app but from the
adb shell, with the app's own server binary on the same port. A process started that way is
not held in the core group Android gives a background app. Measured on the Pixel 9 Pro with a
dark screen (its panel is defective and must stay off): Mistral 7B at 5.6 tokens per second
on its four fast cores against 3.5 through the app, which may use only three of them.
"""
import copy
import hashlib
import hmac
import ipaddress
import json
import os
import re
import secrets
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

ACTOR_PREFIX = 'dashboard-replicas-'
LEASE_REASON = 'replica_pool_ownership'
MODEL_DIR = '/storage/emulated/0/Android/data/com.distai.app/files/models/'
NAME = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,127}\.gguf')
DEVICE = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,63}')
STOP_SECONDS = 30
MAX_COPIES = 16
TRANSIENT = (OSError, ValueError, urllib.error.URLError)
SHELL_LOG = '/data/local/tmp/cluster-copy.log'
SHELL_CORES = 'for c in /sys/devices/system/cpu/cpu[0-9]*; do echo "${c##*cpu} $(cat $c/cpu_capacity 2>/dev/null)"; done'
APP_PATH = re.compile(r'(?m)^package:(/data/app/[A-Za-z0-9_.=~/-]+)/base\.apk\s*$')
SHELL_BINARY = re.compile(r'/data/local/tmp/[A-Za-z0-9][A-Za-z0-9._-]{0,63}')   # a server binary the operator put on the phone


class PoolError(ValueError):
    pass


def load_budget(size):
    return min(900, max(90, (size // (1024 * 1024)) // 5))


def hash_budget(size):
    return min(600, max(30, 60 + (size // (8 * 1024 * 1024))))


def thread_tuning(capability):
    """Thread settings for a single-phone instance, from what the phone reports about itself.

    Generation threads stay on the fast cores (the app's default). Batch threads, used for
    the prompt, follow them when the phone has four or more fast cores: with the app's
    default of one batch thread per core, a 17-token prompt took 3.1 to 6.9 s on the four
    phones built that way and 0.1 s on a phone with two fast cores (04.12.2026).
    Returns None when the phone does not take thread settings.
    """
    if not isinstance(capability, dict) or capability.get('supported') is not True:
        return None
    limit = capability.get('max_threads')
    fast = capability.get('default_cpu_threads')
    batch = capability.get('default_batch_threads')
    poll = capability.get('default_poll')
    if type(limit) is not int or any(type(x) is not int or not 1 <= x <= limit for x in (fast, batch)) or type(poll) is not int or not 0 <= poll <= 100:
        return None
    return {'cpu_threads': fast, 'batch_threads': fast if fast >= 4 else batch, 'poll': poll}


def shell_cores(listing):
    """Thread settings for a server started from the adb shell: one thread on each core that
    has at least half the capacity of the strongest one. listing: lines of 'core capacity'.
    Returns {'cpu_threads', 'batch_threads', 'mask'} or None when the listing is unusable."""
    rows = []
    for line in listing.splitlines() if isinstance(listing, str) else []:
        parts = line.split()
        if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit() and int(parts[0]) < 64 and int(parts[1]) > 0:
            rows.append((int(parts[0]), int(parts[1])))
    if not rows or len({core for core, _ in rows}) != len(rows):
        return None
    top = max(capacity for _, capacity in rows)
    big = sorted(core for core, capacity in rows if capacity * 2 >= top)
    return {'cpu_threads': len(big), 'batch_threads': len(big), 'mask': '%x' % sum(1 << core for core in big)}


def weighted_layer_counts(layers, weights, caps):
    """Layers per phone in proportion to its speed, at least one each, none above its cap.

    weights and caps are lists in the phones' order. Returns a list of counts that sums to
    `layers`, or None when the caps cannot hold the model or an input is unusable. Measured
    04.12.2026 with Mistral 7B over three phones: 3.1 to 3.2 tok/s with more layers on the
    fast phones against 2.6 with the planner's split over four.
    """
    n = len(weights)
    if type(layers) is not int or n == 0 or len(caps) != n or layers < n or any(type(c) is not int or c < 1 for c in caps) \
            or any(type(w) not in (int, float) or w <= 0 for w in weights) or sum(caps) < layers:
        return None
    counts = [1] * n
    for _ in range(layers - n):
        # the next layer goes to the phone that is furthest below its share and still has room
        open_ = [i for i in range(n) if counts[i] < caps[i]]
        best = max(open_, key=lambda i: (weights[i] / sum(weights) * layers - counts[i], weights[i], -i))
        counts[best] += 1
    return counts


def usable_tuning(stored, derived):
    """A thread setting kept from an earlier start, or the one derived from the phone's cores.

    The kept one is dropped when it asks for more generation threads than the phone now
    reports fast cores for the app: four threads pinned on three cores ran Mistral 7B at
    0.29 instead of 3.5 tokens per second on the Pixel 9 Pro (04.12.2026).
    """
    if not isinstance(stored, dict):
        return derived if isinstance(derived, dict) else None
    if isinstance(derived, dict) and type(stored.get('cpu_threads')) is int and type(derived.get('cpu_threads')) is int \
            and stored['cpu_threads'] > derived['cpu_threads']:
        return derived
    return stored


class ReplicaPool:
    def __init__(self, runtime, core, state_path=None, verify_http=None, sleep=time.sleep, clock=time.monotonic, shell_devices=None, shell_binary=None):
        self.shell_devices = shell_devices or (lambda: set())   # ids of the phones whose copy is started from the adb shell
        # (device id, model id) -> path of another server binary on the phone, or None for the app's own.
        # Needed for models the app's build cannot load (Inkling: llama.cpp master; SenseNova-Loop: its fork).
        self.shell_binary = shell_binary or (lambda name, model_id: None)
        self.s = runtime
        self.core = core
        self.path = Path(state_path or (runtime.REG.root / 'dashboard-replica-pool.json'))
        self.verify_http = verify_http
        self.sleep = sleep
        self.clock = clock
        self.lock = threading.RLock()
        self.data = self._load()

    # ------------------------------------------------------------------ state
    @staticmethod
    def _empty():
        return {'version': 2, 'state': 'stopped', 'actor': None, 'pool_id': None, 'model': None, 'context_tokens': None, 'members': {}, 'error': None}

    def _load(self):
        try:
            with self.path.open('rb') as f:
                raw = f.read(1048577)
        except FileNotFoundError:
            return self._empty()
        if len(raw) > 1048576:
            raise PoolError('invalid_pool_state')
        data = json.loads(raw)
        if not isinstance(data, dict) or not isinstance(data.get('members'), dict):
            raise PoolError('invalid_pool_state')
        if data.get('version') == 1 and data.get('state') == 'stopped' and not data['members']:
            return self._empty()
        if data.get('version') != 2:
            raise PoolError('invalid_pool_state')
        return data

    def _save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix='.replica-pool-', dir=self.path.parent)
        try:
            with os.fdopen(fd, 'w', encoding='utf8') as f:
                if hasattr(os, 'fchmod'):
                    os.fchmod(f.fileno(), 0o600)
                json.dump(self.data, f, separators=(',', ':'))
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.path)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)

    def _set(self, name, **fields):
        with self.lock:
            member = self.data['members'].get(name)
            if member is not None:
                member.update(fields)
                self._save()

    def _drop(self, name):
        with self.lock:
            self.data['members'].pop(name, None)
            self._save()

    def _settle(self):
        """Overall state from what the members are."""
        with self.lock:
            members = self.data['members']
            if any(m['state'] == 'ready' for m in members.values()):
                self.data['state'] = 'active'
            elif members:
                self.data['state'] = 'uncertain'
            else:
                self.data = dict(self._empty(), error=self.data.get('error'))
            self._save()
            return self.data['state']

    def public(self):
        with self.lock:
            data = copy.deepcopy(self.data)
        model = data.get('model') or {}
        return {'state': data['state'], 'pool_id': data.get('pool_id'), 'model_id': model.get('id'), 'context_tokens': data.get('context_tokens'), 'error': data.get('error'),
                'members': [{'id': name, 'state': m.get('state'), 'slots': m.get('slots'), 'n_ctx': m.get('n_ctx'), 'error': m.get('error'), 'need_bytes': m.get('need_bytes'), 'tuning': m.get('tuning'),
                             'runner': m.get('runner') or 'app'}
                            for name, m in sorted(data['members'].items())]}

    def ready(self):
        """Copies that take requests: [{'id','host','port','slots'}]."""
        with self.lock:
            return [{'id': name, 'host': m['transport'].rsplit(':', 1)[0], 'port': m['ports']['api'], 'slots': m.get('slots') or 1}
                    for name, m in sorted(self.data['members'].items()) if m.get('state') == 'ready']

    def owns(self, name, serial, lease):
        """True if this lease is the pool's own pin on one of its phones."""
        with self.lock:
            actor = self.data.get('actor')
            member = self.data['members'].get(name)
            expected = member.get('lease_hash') if member else None
            known = member.get('serial') if member else None
        if not isinstance(actor, str) or not actor.startswith(ACTOR_PREFIX) or known != serial or not isinstance(lease, dict):
            return False
        token = lease.get('token')
        if lease.get('actor') != actor or lease.get('uncertain') is not True or lease.get('reason') != LEASE_REASON or not isinstance(token, str) or not isinstance(expected, str):
            return False
        return hmac.compare_digest(expected, hashlib.sha256(token.encode()).hexdigest())

    # ---------------------------------------------------------------- helpers
    def _entry(self, name):
        if not isinstance(name, str) or not DEVICE.fullmatch(name):
            raise PoolError('invalid_device')
        transport = self.s.REG.read().get(name)
        if not isinstance(transport, str) or ':' not in transport:
            raise PoolError('unregistered_device')
        host, port = transport.rsplit(':', 1)
        try:
            ip = ipaddress.ip_address(host)
        except ValueError:
            raise PoolError('invalid_transport') from None
        if ip.version != 4 or not self.s.private_ip(ip) or not port.isdecimal() or not 1 <= int(port) <= 65535:
            raise PoolError('invalid_transport')
        identity = self.s.REG.device_identity(name)
        return identity['serial'], transport, identity

    def _token(self, name):
        with self.lock:
            member = copy.deepcopy(self.data['members'].get(name))
            actor = self.data.get('actor')
        if member is None:
            raise PoolError('not_a_member')
        lease = self.s.REG.lease(member['serial'])
        if not self.owns(name, member['serial'], lease):
            raise PoolError('claim_mismatch')
        return member, actor, lease['token']

    @staticmethod
    def _host(member):
        return member['transport'].rsplit(':', 1)[0]

    def _status(self, member):
        return self.s.getjson(f'http://{self._host(member)}:{member["ports"]["status"]}/status')

    def _post(self, member, path, payload):
        request = urllib.request.Request(f'http://{self._host(member)}:{member["ports"]["status"]}{path}', data=json.dumps(payload, separators=(',', ':')).encode(), headers={'Content-Type': 'application/json'})
        with self.s.phone_open(request, timeout=5) as response:
            if response.status not in (200, 202):
                raise PoolError('control_rejected')
            response.read(4096)

    def healthy(self, host, port):
        try:
            with self.s.phone_open(f'http://{host}:{port}/health', timeout=2) as response:
                return response.status == 200
        except TRANSIENT:
            return False

    def _serves(self, member, model_id):
        """(slots, context) if this phone answers with the expected model, else None."""
        host, port = self._host(member), member['ports']['api']
        if not self.healthy(host, port):
            return None
        props = self.s.getjson(f'http://{host}:{port}/props')
        path = props.get('model_alias') or props.get('model_path')
        if not isinstance(path, str) or Path(path).name != model_id or props.get('is_sleeping') is True:
            return None
        slots = props.get('total_slots')
        settings = props.get('default_generation_settings')
        n_ctx = settings.get('n_ctx') if isinstance(settings, dict) else None
        return (slots if type(slots) is int and 1 <= slots <= 64 else 1), (n_ctx if type(n_ctx) is int and n_ctx > 0 else None)

    # ------------------------------------------------------------ shell runner
    @staticmethod
    def _shell(member):
        return member.get('runner') == 'shell'

    @staticmethod
    def _shell_pattern(member):
        # The first letter in brackets keeps the pattern from matching the command line of the shell that carries it.
        binary = member.get('binary')
        base = binary.rsplit('/', 1)[-1] if isinstance(binary, str) and binary else ''
        head = '[%s]%s' % (base[0], base[1:].replace('.', '\\.')) if base else '[l]ibllamaserver_v[0-9]*\\.so'
        return head + ' .*--port %d( |$)' % member['ports']['api']

    def _shell_process(self, member):
        """True if a server started from the shell is running on this phone's API port."""
        return bool(self.s.adb_run(member['transport'], "pgrep -f '%s' || true" % self._shell_pattern(member)).strip())

    def _shell_settings(self, member, status, name=None, model_id=None):
        """Server binary and thread settings for a copy started from the shell."""
        chosen = self.shell_binary(name, model_id)
        if chosen is not None:
            if not isinstance(chosen, str) or not SHELL_BINARY.fullmatch(chosen):
                raise PoolError('server_binary_invalid')
            binary = chosen
        else:
            variant = status.get('variant')
            if not isinstance(variant, str) or not re.fullmatch(r'v[0-9]{1,3}', variant):
                raise PoolError('server_variant_unknown')
            found = APP_PATH.search(self.s.adb_run(member['transport'], 'pm', 'path', 'com.distai.app'))
            if not found:
                raise PoolError('server_binary_unknown')
            binary = f'{found.group(1)}/lib/arm64/libllamaserver_{variant}.so'
        if self.s.adb_run(member['transport'], "ls '%s' >/dev/null 2>&1 && echo present || true" % binary).strip() != 'present':
            raise PoolError('server_binary_missing')
        cores = shell_cores(self.s.adb_run(member['transport'], SHELL_CORES))
        if not cores:
            raise PoolError('cores_unknown')
        return binary, dict(cores, runner='shell')

    def _shell_start(self, member, model, ctx, tuning):
        script = ("export HOME=/data/local/tmp TMPDIR=/data/local/tmp; nohup '%s' -m '%s' -c %d -np 1 -t %d -tb %d --cpu-strict 1 -C %s --host 0.0.0.0 --port %d --metrics > %s 2>&1 < /dev/null &"
                  % (member['binary'], MODEL_DIR + model['id'], ctx, tuning['cpu_threads'], tuning['batch_threads'], tuning['mask'], member['ports']['api'], SHELL_LOG))
        self.s.adb_run(member['transport'], script, timeout=10)

    def _shell_stop(self, member):
        self.s.adb_run(member['transport'], "pkill -f '%s' || true" % self._shell_pattern(member), timeout=10)

    @staticmethod
    def _reason(exc):
        text = str(exc)
        return text if re.fullmatch(r'[a-z0-9_]{1,64}', text) else type(exc).__name__

    # ------------------------------------------------------------------ start
    def start(self, model, ctx, devices, progress=None):
        """Start one copy of `model` on each device. devices: [{'id', 'need_bytes'}], checked and ordered by the caller.

        Returns {'state', 'started': [...], 'failed': {device: reason}}. A device that
        fails before the phone was told to start is simply left out.
        """
        if not isinstance(model, dict) or not isinstance(model.get('id'), str) or not NAME.fullmatch(model['id']):
            raise PoolError('invalid_model')
        size = model.get('size_bytes')
        digest = model.get('sha256')
        if type(size) is not int or not 1 <= size <= 128 * 1024 ** 3 or not isinstance(digest, str) or not re.fullmatch(r'[0-9a-f]{64}', digest):
            raise PoolError('invalid_model')
        if type(ctx) is not int or not 128 <= ctx <= 131072:
            raise PoolError('invalid_context')
        names = [d.get('id') for d in devices] if isinstance(devices, list) else None
        if not names or len(names) > MAX_COPIES or len(set(names)) != len(names) or any(type(d.get('need_bytes')) is not int or d['need_bytes'] <= 0 for d in devices):
            raise PoolError('invalid_devices')
        with self.lock:
            if self.data['state'] != 'stopped' or self.data['members'] or self.data.get('actor'):
                raise PoolError('pool_busy')
            # The actor is on disk before the first claim, so a crash in between can be reconciled.
            self.data = dict(self._empty(), state='starting', actor=ACTOR_PREFIX + secrets.token_hex(12), pool_id=secrets.token_urlsafe(18),
                             model={'id': model['id'], 'sha256': digest, 'size_bytes': size}, context_tokens=ctx)
            self._save()
        failed = self._bring_up(devices)
        if progress:
            progress('started', sorted(set(names) - set(failed)))
        with self.lock:
            started = sorted(name for name, m in self.data['members'].items() if m['state'] == 'ready')
            self.data['error'] = None if started else ('no_copy_started' if failed else None)
        state = self._settle()
        return {'state': state, 'started': started, 'failed': failed}

    def add(self, devices):
        """Add copies to a running pool, e.g. to bring back one that was lost."""
        names = [d.get('id') for d in devices] if isinstance(devices, list) else None
        with self.lock:
            if self.data['state'] != 'active':
                raise PoolError('pool_not_active')
            if not names or len(set(names)) != len(names) or any(n in self.data['members'] for n in names) or len(names) + len(self.data['members']) > MAX_COPIES \
                    or any(type(d.get('need_bytes')) is not int or d['need_bytes'] <= 0 for d in devices):
                raise PoolError('invalid_devices')
        failed = self._bring_up(devices)
        return {'state': self._settle(), 'started': sorted(set(names) - set(failed)), 'failed': failed}

    def _bring_up(self, devices):
        failed = {}
        claimed = []
        for item in devices:
            try:
                self._claim(item['id'], item['need_bytes'])
                claimed.append(item['id'])
            except Exception as exc:
                failed[item['id']] = self._reason(exc)
        threads = [threading.Thread(target=self._start_member, args=(name, failed), daemon=True) for name in claimed]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        return failed

    def _claim(self, name, need_bytes):
        serial, transport, identity = self._entry(name)
        with self.lock:
            actor = self.data['actor']
        with self.s.REG.device_lock(serial, timeout=3):
            if self.s.REG.lease(serial):
                raise PoolError('device_busy')
            if self.s.physical_identity(self.s.Adb(timeout=3), transport) != identity:
                raise PoolError('identity_changed')
            ports = self.s.read_device_ports(transport)
            with self.lock:
                self.data['members'][name] = {'serial': serial, 'hardware': identity.get('model'), 'transport': transport, 'ports': ports, 'lease_hash': None,
                                              'state': 'claiming', 'slots': None, 'n_ctx': None, 'error': None, 'need_bytes': need_bytes, 'tuning': None,
                                              'runner': 'shell' if name in self.shell_devices() else 'app', 'binary': None}
                self._save()
            try:
                lease = self.s.REG.claim(serial, actor, 86400, uncertain_reason=LEASE_REASON)
            except Exception:
                self._drop(name)
                raise
            self._set(name, lease_hash=hashlib.sha256(lease['token'].encode()).hexdigest(), state='claimed')

    def _release(self, name):
        member, actor, token = self._token(name)
        self.s.REG.release(member['serial'], actor, token)
        self._drop(name)

    def _verify_model(self, member, model):
        transport = member['transport']
        path = MODEL_DIR + model['id']
        try:
            output = self.s.adb_run(transport, 'run-as', 'com.distai.app', 'sha256sum', path, timeout=hash_budget(model['size_bytes']))
        except subprocess.CalledProcessError as exc:
            error = exc.stderr.decode('utf8', 'replace').strip() if isinstance(exc.stderr, bytes) else (exc.stderr or '').strip()
            if error != f'sha256sum: {path}: Permission denied' or self.verify_http is None:
                raise PoolError('model_unreadable') from exc
            self.verify_http(self._host(member), member['ports'], model)
            return
        if (output.split() or [''])[0] != model['sha256']:
            raise PoolError('model_hash_mismatch')

    def _preflight(self, member, model, name=None):
        """Everything that must hold before the phone is told to load. Returns the thread settings to use."""
        status = self._status(member)
        if status.get('canCoord') is not True:
            raise PoolError('cannot_hold_whole_model')
        if status.get('coordinator') is not False or status.get('apiReady') is True:
            raise PoolError('coordinator_running')
        if status.get('replica') is True:
            raise PoolError('unowned_replica_running')
        if not isinstance(status.get('models'), list) or model['id'] not in status['models']:
            raise PoolError('model_missing')
        level = self.s.thermal(self.s.adb_run(member['transport'], 'dumpsys', 'thermalservice'))
        if level is None:
            raise PoolError('thermal_unknown')
        if level >= 3:
            raise PoolError('thermal_hold')
        match = re.search(r'(?m)^MemAvailable:\s+(\d+)\s+kB', self.s.adb_run(member['transport'], 'cat', '/proc/meminfo'))
        if not match:
            raise PoolError('memory_unknown')
        if self.core.node_budget_bytes(int(match.group(1)) * 1024, True) < member['need_bytes']:
            raise PoolError('insufficient_per_node_memory')
        self._verify_model(member, model)
        if self._shell(member):
            binary, tuning = self._shell_settings(member, status, name, model['id'])
            member['binary'] = binary
            if self._shell_process(member):
                raise PoolError('unowned_shell_server_running')
            return tuning
        return thread_tuning(status.get('coordinator_cpu_tuning'))

    def _start_member(self, name, failed):
        with self.lock:
            member = copy.deepcopy(self.data['members'][name])
            model = copy.deepcopy(self.data['model'])
            ctx = self.data['context_tokens']
        told = False
        try:
            self._token(name)
            tuning = self._preflight(member, model, name)
            self._set(name, state='starting', tuning=tuning, binary=member.get('binary'))
            told = True
            if self._shell(member):
                self._shell_start(member, model, ctx, tuning)
            else:
                self._post(member, '/coord/start', dict({'model': model['id'], 'source': '', 'ngl': 0, 'ctx': ctx}, **(tuning or {})))
            deadline = self.clock() + load_budget(model['size_bytes'])
            while self.clock() < deadline:
                try:
                    status = {'coordinator': True, 'apiReady': True} if self._shell(member) else self._status(member)
                    if status.get('coordinator') is True and status.get('apiReady') is True:
                        serving = self._serves(member, model['id'])
                        if serving:
                            self._set(name, state='ready', slots=serving[0], n_ctx=serving[1], error=None)
                            return
                except PoolError:
                    raise
                except TRANSIENT:
                    pass
                self.sleep(2)
            raise PoolError('start_unconfirmed')
        except Exception as exc:
            failed[name] = self._reason(exc)
            try:
                if told:
                    # The phone was told to start: tell it to stop even if it reports no model yet.
                    self._stop_member(name, always=True)
                else:
                    self._release(name)
            except Exception:
                self._set(name, state='uncertain', error=failed[name])

    # ------------------------------------------------------------------- stop
    def _stopped(self, member):
        if self._shell(member):
            return not self.healthy(self._host(member), member['ports']['api']) and not self._shell_process(member)
        status = self._status(member)
        return status.get('coordinator') is False and status.get('apiReady') is not True and not self.healthy(self._host(member), member['ports']['api'])

    def _stop_member(self, name, always=False):
        """Stop one copy and give the phone back. Raises and pins the lease if the stop is not confirmed."""
        member, actor, token = self._token(name)
        if self.s.REG.read().get(name) != member['transport']:
            self._set(name, state='uncertain', error='transport_changed')
            raise PoolError('transport_changed')
        self._set(name, state='stopping')
        try:
            if always or not self._stopped(member):
                if self._shell(member):
                    self._shell_stop(member)
                else:
                    self._post(member, '/coord/stop', {})
                deadline = self.clock() + STOP_SECONDS
                while True:
                    try:
                        if self._stopped(member):
                            break
                    except TRANSIENT:
                        pass
                    if self.clock() >= deadline:
                        raise PoolError('stop_unconfirmed')
                    self.sleep(1)
        except Exception as exc:
            self._set(name, state='uncertain', error=self._reason(exc))
            raise
        self.s.REG.release(member['serial'], actor, token)
        self._drop(name)

    def stop(self, only=None):
        """Stop every copy, or just the named ones. Returns {'state', 'stopped', 'failed'}."""
        with self.lock:
            names = sorted(self.data['members']) if only is None else [n for n in only if n in self.data['members']]
            if only is None and self.data['state'] != 'stopped':
                self.data['state'] = 'stopping'
                self._save()
        stopped = []
        failed = {}
        for name in names:
            try:
                self._stop_member(name)
                stopped.append(name)
            except Exception as exc:
                failed[name] = self._reason(exc)
        with self.lock:
            self.data['error'] = 'stop_unconfirmed' if failed else None
        return {'state': self._settle(), 'stopped': stopped, 'failed': failed}

    # ---------------------------------------------------------------- recover
    def recover(self):
        """Bring the stored state in line with the phones: after a restart of the service or an unclear step."""
        with self.lock:
            names = sorted(self.data['members'])
            model = copy.deepcopy(self.data.get('model'))
            actor = self.data.get('actor')
        for name in names:
            with self.lock:
                member = copy.deepcopy(self.data['members'].get(name))
            if member is None:
                continue
            lease = self.s.REG.lease(member['serial'])
            if member.get('lease_hash') is None and lease and lease.get('actor') == actor and lease.get('reason') == LEASE_REASON and isinstance(lease.get('token'), str):
                # Crash between claim and recording its digest: the unique actor identifies it.
                member['lease_hash'] = hashlib.sha256(lease['token'].encode()).hexdigest()
                self._set(name, lease_hash=member['lease_hash'])
            if not self.owns(name, member['serial'], lease):
                if not lease:
                    self._drop(name)
                else:
                    self._set(name, state='uncertain', error='claim_mismatch')
                continue
            try:
                status = {'coordinator': self._shell_process(member)} if self._shell(member) else self._status(member)
                if status.get('coordinator') is True:
                    serving = self._serves(member, model['id']) if model else None
                    if serving:
                        self._set(name, state='ready', slots=serving[0], n_ctx=serving[1], error=None)
                    else:
                        self._set(name, state='uncertain', error='copy_not_serving')
                elif self._stopped(member):
                    self._release(name)
                else:
                    self._set(name, state='uncertain', error='copy_state_unclear')
            except TRANSIENT:
                self._set(name, state='uncertain', error='phone_unreachable')
        return {'state': self._settle()}

    def watch(self):
        """One health round over the serving copies. Returns {device: True | False | None}:
        answering, not answering, or gone. A copy whose process is gone is released, so the
        phone becomes available again."""
        result = {}
        for item in self.ready():
            name = item['id']
            ok = self.healthy(item['host'], item['port'])
            result[name] = ok
            if ok:
                continue
            try:
                with self.lock:
                    member = copy.deepcopy(self.data['members'].get(name))
                gone = member is not None and ((not self._shell_process(member)) if self._shell(member) else self._status(member).get('coordinator') is False)
                if gone:
                    self._release(name)
                    result[name] = None
            except Exception:
                pass
        if None in result.values():
            self._settle()
        return result
