"""Services on the phones: apps, Linux processes and container images, with copies and failover.

What a service is
  app        an APK installed on the chosen phones, optionally started and kept running
  process    a command run as the adb shell user in the service's own folder on the phone,
             with files the caller uploaded (a tool, a script, a static binary)
  container  a container image, flattened on the controller and run on the phone under proot.
             Not Docker: there is no root on these phones, so there are no namespaces and no
             resource limits. The image's file system, entry point and environment are used;
             the network is the phone's own; ports below 1024 cannot be opened.
  program    packages installed into the Linux toolbox (an Alpine root under proot) of every
             phone that can run one

Where things are
  controller  state/workloads.json (what should run where, and what was seen),
              workloads/runtime/<arch>/ (proot, its libraries, a static busybox),
              workloads/images/ (flattened images), workloads/files/ (uploads)
  phone       /data/local/tmp/cluster/rt (runtime), .../wl/<id> (one folder per service),
              .../toolbox (the Linux toolbox)

Failover
  A service says how many copies it wants. `reconcile` compares that with what the phones
  report. A copy whose process ended is started again; a copy on a phone that has been gone
  for LOST_SECONDS is replaced on another phone when the service chooses its phones itself
  ("auto"). Two programs may run this code on the same state (the dashboard and the standby
  service); a file lock lets only one of them reconcile at a time, and the other takes over
  by itself when the first one is gone.
"""
import contextlib
import copy
import hashlib
import json
import os
import re
import shlex
import socket
import tempfile
import threading
import time
import urllib.request
from pathlib import Path

import oci_image
import phone_exec

BASE = phone_exec.BASE
ID = re.compile(r'[a-z0-9][a-z0-9-]{0,39}')
ENV_KEY = re.compile(r'[A-Za-z_][A-Za-z0-9_]{0,63}')
APK_PACKAGE = re.compile(r'[a-z0-9][a-z0-9+._-]{0,63}')
FILE_ID = re.compile(r'[0-9a-f]{16}-[A-Za-z0-9][A-Za-z0-9._-]{0,79}')
DEST = re.compile(r'[A-Za-z0-9._-]+(?:/[A-Za-z0-9._-]+){0,7}')
KINDS = ('container', 'process', 'app', 'program')
TOOLBOX_IMAGE = 'alpine:3.20'
# The last Alpine whose programs read the clock the old 32-bit way. On a 32-bit phone with an old
# kernel the newer ones read nonsense (see ensure_runtime); this one reads the right time there
# (measured on the Galaxy M13: date correct, apk add and an HTTPS request work).
TOOLBOX_IMAGE_OLD_CLOCK = 'alpine:3.12'
GUEST_PATH = '/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin'
LOST_SECONDS = 120          # a phone gone this long has lost its copies
RESERVE_MB = 300            # memory a phone keeps free beyond what a service asks for
MAX_FAILS = 5               # starts in a row on one phone before another phone is tried
MAX_UPLOAD = 512 * 1024 * 1024
MAX_SERVICES = 64
STRAY_SECONDS = 300         # a service folder on a phone that no service claims is removed when it is still unclaimed this much later
START_GRACE = 30            # seconds a fresh copy may take before its port must answer


class WorkloadError(ValueError):
    """A request cannot be done. str() is a short machine word."""


def _words(value, limit=32, each=1000):
    return isinstance(value, list) and 0 < len(value) <= limit and all(isinstance(x, str) and len(x) <= each and '\x00' not in x for x in value)


def normalize(spec):
    """A service description as stored. Raises WorkloadError naming the field that is wrong."""
    def bad(field):
        return WorkloadError('invalid_' + field)
    if not isinstance(spec, dict):
        raise bad('request')
    known = {'id', 'name', 'kind', 'image', 'command', 'entrypoint', 'env', 'files', 'workdir', 'port', 'health', 'replicas', 'hosts',
             'exclude', 'ramMb', 'autostart', 'apk', 'package', 'start', 'packages', 'appId', 'desc'}
    if set(spec) - known:
        raise WorkloadError('unknown_field_' + sorted(set(spec) - known)[0])
    out = {}
    out['id'] = spec.get('id')
    if not isinstance(out['id'], str) or not ID.fullmatch(out['id']):
        raise bad('id')
    out['name'] = spec.get('name', out['id'])
    if not isinstance(out['name'], str) or not 0 < len(out['name']) <= 60:
        raise bad('name')
    out['kind'] = spec.get('kind')
    if out['kind'] not in KINDS:
        raise bad('kind')
    out['desc'] = spec.get('desc', '')
    out['appId'] = spec.get('appId', '')
    if not isinstance(out['desc'], str) or len(out['desc']) > 200 or not isinstance(out['appId'], str) or (out['appId'] and not ID.fullmatch(out['appId'])):
        raise bad('desc')
    env = spec.get('env', {})
    if not isinstance(env, dict) or len(env) > 40 or any(not isinstance(k, str) or not ENV_KEY.fullmatch(k) or not isinstance(v, str) or len(v) > 2000 or '\x00' in v for k, v in env.items()):
        raise bad('env')
    out['env'] = dict(env)
    command = spec.get('command')
    if isinstance(command, str) and 0 < len(command) <= 3000:
        command = ['sh', '-c', command]
    if command is not None and not _words(command):
        raise bad('command')
    out['command'] = command
    entrypoint = spec.get('entrypoint')
    if entrypoint is not None and entrypoint != [] and not _words(entrypoint):
        raise bad('entrypoint')
    out['entrypoint'] = entrypoint
    files = spec.get('files', [])
    if not isinstance(files, list) or len(files) > 20:
        raise bad('files')
    out['files'] = []
    for item in files:
        if not isinstance(item, dict) or set(item) - {'file', 'dest', 'mode'} or not isinstance(item.get('file'), str) or not FILE_ID.fullmatch(item['file']):
            raise bad('files')
        dest = item.get('dest', item['file'].split('-', 1)[1])
        if not isinstance(dest, str) or not DEST.fullmatch(dest) or '..' in dest.split('/') or item.get('mode', '644') not in ('644', '755'):
            raise bad('files')
        out['files'].append({'file': item['file'], 'dest': dest, 'mode': item.get('mode', '644')})
    out['workdir'] = spec.get('workdir')
    if out['workdir'] is not None and (not isinstance(out['workdir'], str) or not re.fullmatch(r'/[A-Za-z0-9._/-]{0,200}', out['workdir']) or '..' in out['workdir']):
        raise bad('workdir')
    out['port'] = spec.get('port')
    if out['port'] is not None and (type(out['port']) is not int or not 1024 <= out['port'] <= 65535):
        raise bad('port')
    health = spec.get('health') or {'type': 'tcp' if out['port'] else 'process'}
    if not isinstance(health, dict) or set(health) - {'type', 'path', 'grace'} or health.get('type') not in ('process', 'tcp', 'http'):
        raise bad('health')
    if health['type'] != 'process' and not out['port']:
        raise bad('health')
    path, grace = health.get('path', '/'), health.get('grace', START_GRACE)
    if not isinstance(path, str) or not re.fullmatch(r'/[A-Za-z0-9._~/?&=%-]{0,200}', path) or type(grace) is not int or not 0 <= grace <= 900:
        raise bad('health')
    out['health'] = {'type': health['type'], 'path': path, 'grace': grace}
    out['replicas'] = spec.get('replicas', 1)
    if type(out['replicas']) is not int or not 1 <= out['replicas'] <= 8:
        raise bad('replicas')
    hosts = spec.get('hosts', 'auto')
    if hosts != 'auto' and (not isinstance(hosts, list) or not hosts or len(set(hosts)) != len(hosts) or any(not isinstance(h, str) or not phone_exec.NAME.fullmatch(h) for h in hosts)):
        raise bad('hosts')
    out['hosts'] = hosts
    if hosts != 'auto':
        out['replicas'] = len(hosts)
    exclude = spec.get('exclude', [])
    if not isinstance(exclude, list) or any(not isinstance(h, str) or not phone_exec.NAME.fullmatch(h) for h in exclude):
        raise bad('exclude')
    out['exclude'] = list(exclude)
    out['ramMb'] = spec.get('ramMb', 64)
    if type(out['ramMb']) is not int or not 0 <= out['ramMb'] <= 16384:
        raise bad('ramMb')
    out['autostart'] = spec.get('autostart', True)
    if type(out['autostart']) is not bool:
        raise bad('autostart')
    kind = out['kind']
    if kind == 'container':
        try:
            oci_image.parse_reference(spec.get('image'))
        except oci_image.ImageError as exc:
            raise bad('image') from exc
        out['image'] = spec['image']
    elif kind == 'process':
        if not out['command']:
            raise bad('command')
    elif kind == 'app':
        apk, package, start = spec.get('apk'), spec.get('package'), spec.get('start') or {'type': 'none'}
        if not isinstance(apk, str) or not (FILE_ID.fullmatch(apk) or re.fullmatch(r'apk[A-Za-z0-9._-]*/[A-Za-z0-9._-]+\.apk', apk)):
            raise bad('apk')
        if not isinstance(package, str) or not phone_exec.PACKAGE.fullmatch(package):
            raise bad('package')
        if not isinstance(start, dict) or set(start) - {'type', 'component'} or start.get('type') not in ('none', 'activity', 'service'):
            raise bad('start')
        component = start.get('component')
        if component is not None and (not isinstance(component, str) or not phone_exec.COMPONENT.fullmatch(component) or component.split('/')[0] != package):
            raise bad('start')
        if start['type'] == 'service' and not component:
            raise bad('start')
        out.update(apk=apk, package=package, start={'type': start['type'], 'component': component})
    else:
        packages = spec.get('packages')
        if not isinstance(packages, list) or not 0 < len(packages) <= 20 or any(not isinstance(p, str) or not APK_PACKAGE.fullmatch(p) for p in packages):
            raise bad('packages')
        out['packages'] = list(packages)
        out['hosts'], out['replicas'] = 'all', 1
    return out


def retry_delay(fails):
    return min(300, 15 * 2 ** max(0, fails - 1))


def plan(service, seen, online, now, candidates):
    """What to do next for one service. Changes `service['placements']` to what was seen and
    returns a list of (action, phone). Pure: no phone is touched here.

    seen        {phone: 'up' | 'down' | 'unhealthy'} for this service, from phones that answered
    online      set of phones that are attached now
    candidates  callable(n) -> up to n further phones that may carry a copy, best first
    """
    places = service.setdefault('placements', {})
    actions = []
    for phone, place in places.items():
        if phone in online:
            place['seen'] = now
            state = seen.get(phone)
            if state == 'up':
                if place['state'] in ('starting', 'running', 'lost', 'failed') and not (place['state'] == 'failed' and place.get('unhealthy')):
                    if place['state'] != 'running':
                        place['since'] = now
                    place.update(state='running', error='')
                    if now - place.get('since', now) > 2 * START_GRACE:
                        place['fails'] = 0
            elif state in ('down', 'unhealthy') and place['state'] in ('running', 'starting', 'lost'):
                if state == 'unhealthy' and now - place.get('since', now) < service['health']['grace']:
                    continue
                place.update(state='failed', error='Port antwortet nicht' if state == 'unhealthy' else 'Prozess beendet',
                             fails=place.get('fails', 0) + 1, since=now, unhealthy=state == 'unhealthy')
                place['retryAt'] = now + retry_delay(place['fails'])
        elif place['state'] in ('pending', 'running', 'starting', 'failed') and now - place.get('seen', now) > LOST_SECONDS:
            place.update(state='lost', since=now, error='Handy nicht erreichbar')
    if service.get('removing'):
        return [('remove', phone) for phone in places if phone in online] or ([('drop', '')] if not places else [])
    if service['desired'] != 'running':
        return [('stop', phone) for phone, place in places.items() if phone in online and place['state'] in ('running', 'starting', 'failed', 'pending', 'lost')]
    auto = service['hosts'] in ('auto', 'all')
    for phone, place in places.items():
        if phone not in online:
            continue
        if place.get('retire'):
            continue
        if place['state'] == 'pending' or place.get('redo'):
            actions.append(('start', phone))
        elif place['state'] == 'failed' and now >= place.get('retryAt', 0):
            actions.append(('start', phone))
        elif place['state'] == 'stopped':
            actions.append(('start', phone))
    if service['hosts'] == 'all':
        for phone in candidates(64):
            places[phone] = {'state': 'pending', 'since': now, 'seen': now, 'fails': 0, 'error': ''}
            actions.append(('start', phone))
        return actions
    if not auto:
        for phone in service['hosts']:
            if phone not in places:
                places[phone] = {'state': 'pending', 'since': now, 'seen': now, 'fails': 0, 'error': ''}
                if phone in online:
                    actions.append(('start', phone))
        for phone in [p for p in places if p not in service['hosts']]:
            if phone in online:
                actions.append(('remove', phone))
        return actions

    def counts(place):
        if place.get('retire'):
            return False
        return place['state'] in ('pending', 'starting', 'running', 'stopped') or (place['state'] == 'failed' and place.get('fails', 0) < MAX_FAILS)
    good = [p for p, place in places.items() if counts(place)]
    missing = service['replicas'] - len(good)
    if missing > 0:
        for phone in candidates(missing):
            places[phone] = {'state': 'pending', 'since': now, 'seen': now, 'fails': 0, 'error': ''}
            actions.append(('start', phone))
            good.append(phone)
    surplus = len(good) - service['replicas']
    order = {'pending': 0, 'failed': 1, 'starting': 2, 'running': 3}
    for phone in sorted(good, key=lambda p: (order.get(places[p]['state'], 0), -places[p].get('since', 0)))[:max(0, surplus)]:
        places[phone]['retire'] = True
    running = sum(1 for place in places.values() if place['state'] == 'running' and not place.get('retire'))
    for phone, place in places.items():
        # A copy that is being replaced leaves once enough others run; one that was lost or
        # gave up is cleaned away as soon as its phone can be reached.
        leaving = place.get('retire') and running >= service['replicas']
        spare = place['state'] in ('lost', 'failed') and not counts(place) and len(good) >= service['replicas']
        if (leaving or spare or (place.get('retire') and place['state'] in ('pending', 'failed', 'stopped'))) and phone in online:
            actions.append(('remove', phone))
            actions[:] = [a for a in actions if a != ('start', phone)]
    return actions


class Workloads:
    def __init__(self, root, phones, lock, fetch_image=oci_image.fetch, clock=time.time, busy=None, catalog_path=None,
                 connect=socket.create_connection, urlopen=urllib.request.urlopen):
        self.root = Path(root)
        self.phones = phones
        self.lock = lock
        self.fetch_image = fetch_image
        self.clock = clock
        self.busy = busy or (lambda: set())
        self.catalog_path = Path(catalog_path) if catalog_path else None
        self.connect = connect
        self.urlopen = urlopen
        self.path = self.root / 'state' / 'workloads.json'
        self.runtime = self.root / 'workloads' / 'runtime'
        self.images = self.root / 'workloads' / 'images'
        self.files = self.root / 'workloads' / 'files'
        self.wake = threading.Event()
        self.last_pass = {'at': None, 'result': 'never', 'actions': 0}
        self._refreshed = set()
        self._actions = 0
        self._strays = {}           # (phone, folder) -> when it was first seen without an owner
        self._stray_look = 0

    # ---- state --------------------------------------------------------------------------

    def load(self):
        try:
            data = json.loads(self.path.read_text(encoding='utf-8'))
            if isinstance(data, dict) and isinstance(data.get('workloads'), dict):
                data.setdefault('devices', {})
                data.setdefault('catalog', {})
                data.setdefault('tasks', [])
                return data
        except (OSError, ValueError):
            pass
        return {'version': 1, 'workloads': {}, 'devices': {}, 'catalog': {}, 'tasks': []}

    @contextlib.contextmanager
    def state(self):
        """Read, change and write the state as one step across processes."""
        with self.lock(self.path.with_name('.workloads.lock'), 20):
            data = self.load()
            yield data
            self.path.parent.mkdir(parents=True, exist_ok=True)
            handle, temp = tempfile.mkstemp(dir=self.path.parent, prefix='.workloads-', suffix='.tmp')
            try:
                with os.fdopen(handle, 'w', encoding='utf-8') as out:
                    json.dump(data, out, indent=1)
                    out.write('\n')
                os.replace(temp, self.path)
            finally:
                if os.path.exists(temp):
                    os.unlink(temp)

    def kick(self):
        self.wake.set()

    def _event(self, service, text):
        service.setdefault('events', []).append({'t': int(self.clock()), 'text': text})
        del service['events'][:-20]

    def _task(self, data, title, target, ref, actor, status='running'):
        data['seq'] = data.get('seq', 0) + 1
        task = {'id': 'w-' + str(data['seq']), 'at': int(self.clock()), 'title': title, 'target': target, 'ref': ref, 'actor': actor,
                'status': status, 'progress': 100 if status != 'running' else 10, 'step': ''}
        data['tasks'].insert(0, task)
        del data['tasks'][30:]
        return task['id']

    def _task_done(self, data, ref, ok, step=''):
        for task in data['tasks']:
            if task['ref'] == ref and task['status'] == 'running':
                task.update(status='ok' if ok else 'error', progress=100 if ok else task['progress'], step=step)

    # ---- what callers ask for -----------------------------------------------------------

    def list(self):
        slots = self._slots()
        return [self.public(s, slots) for s in sorted(self.load()['workloads'].values(), key=lambda s: s['id'])]

    def get(self, ident):
        service = self.load()['workloads'].get(ident)
        if service is None:
            raise WorkloadError('unknown_service')
        return self.public(service, self._slots())

    def _slots(self):
        try:
            return self.phones.slots()
        except (OSError, ValueError):
            return {}

    @staticmethod
    def addresses(service, slots):
        """Where the running copies of a service with a port answer: {phone: 'address:port'}."""
        if not service.get('port'):
            return {}
        out = {}
        for phone, place in sorted(service.get('placements', {}).items()):
            host = str(slots.get(phone) or '').rsplit(':', 1)[0]
            if place['state'] == 'running' and not place.get('retire') and re.fullmatch(r'\d{1,3}(?:\.\d{1,3}){3}', host):
                out[phone] = host + ':' + str(service['port'])
        return out

    @classmethod
    def public(cls, service, slots=None):
        out = {k: copy.deepcopy(v) for k, v in service.items()}
        places = service.get('placements', {})
        out['running'] = sum(1 for p in places.values() if p['state'] == 'running' and not p.get('retire'))
        out['addresses'] = cls.addresses(service, slots or {})
        return out

    def create(self, spec, actor):
        service = normalize(spec)
        if service['kind'] == 'app' and FILE_ID.fullmatch(service['apk']) and not (self.files / service['apk']).is_file():
            raise WorkloadError('unknown_file')
        for item in service['files']:
            if not (self.files / item['file']).is_file():
                raise WorkloadError('unknown_file')
        with self.state() as data:
            if service['id'] in data['workloads']:
                raise WorkloadError('service_exists')
            if len(data['workloads']) >= MAX_SERVICES:
                raise WorkloadError('too_many_services')
            now = int(self.clock())
            service.update(desired='running' if service['autostart'] else 'stopped', createdBy=actor, createdAt=now, placements={}, events=[])
            self._event(service, 'angelegt von ' + actor)
            data['workloads'][service['id']] = service
            self._task(data, service['name'] + ' einrichten', 'alle Geräte' if service['hosts'] == 'all' else ('Cluster wählt das Gerät' if service['hosts'] == 'auto' else ' · '.join(service['hosts'])), service['id'], actor)
        self.kick()
        return self.get(service['id'])

    def _change(self, ident, change, actor, text):
        with self.state() as data:
            service = data['workloads'].get(ident)
            if service is None:
                raise WorkloadError('unknown_service')
            if service.get('removing'):
                raise WorkloadError('service_is_being_removed')
            change(service, data)
            self._event(service, text + ' (' + actor + ')')
        self.kick()
        return self.get(ident)

    def set_running(self, ident, on, actor):
        def change(service, data):
            service['desired'] = 'running' if on else 'stopped'
            for place in service['placements'].values():
                if on and place['state'] in ('stopped', 'failed'):
                    place.update(state='pending', fails=0, retryAt=0)
        return self._change(ident, change, actor, 'Start angefordert' if on else 'Stopp angefordert')

    def set_autostart(self, ident, on, actor):
        if type(on) is not bool:
            raise WorkloadError('invalid_autostart')
        return self._change(ident, lambda service, data: service.update(autostart=on), actor, 'Autostart ' + ('an' if on else 'aus'))

    def restart(self, ident, actor):
        def change(service, data):
            service['desired'] = 'running'
            for place in service['placements'].values():
                place['redo'] = True
            self._task(data, service['name'] + ' neu starten', ' · '.join(sorted(service['placements'])) or '–', ident, actor)
        return self._change(ident, change, actor, 'Neustart angefordert')

    def update(self, ident, actor):
        def change(service, data):
            if service['kind'] not in ('container', 'app', 'program'):
                raise WorkloadError('nothing_to_update')
            service['desired'] = 'running'
            service['refresh'] = True
            for place in service['placements'].values():
                place['redo'] = True
            self._task(data, service['name'] + ' aktualisieren', ' · '.join(sorted(service['placements'])) or '–', ident, actor)
        return self._change(ident, change, actor, 'Update angefordert')

    def scale(self, ident, replicas, actor):
        if type(replicas) is not int or not 1 <= replicas <= 8:
            raise WorkloadError('invalid_replicas')

        def change(service, data):
            if service['hosts'] != 'auto':
                raise WorkloadError('phones_are_fixed')
            service['replicas'] = replicas
        return self._change(ident, change, actor, 'skaliert auf ' + str(replicas))

    def migrate(self, ident, source, target, actor):
        def change(service, data):
            places = service['placements']
            if service['hosts'] == 'all' or source not in places or target in places or target not in self.phones.slots():
                raise WorkloadError('invalid_move')
            if service['hosts'] != 'auto':
                service['hosts'] = [target if h == source else h for h in service['hosts']]
            else:
                places[source]['retire'] = True
            places[target] = {'state': 'pending', 'since': int(self.clock()), 'seen': int(self.clock()), 'fails': 0, 'error': ''}
            self._task(data, service['name'] + ' umziehen', source + ' → ' + target, ident, actor)
        return self._change(ident, change, actor, 'Umzug ' + source + ' → ' + target)

    def remove(self, ident, actor, force=False):
        with self.state() as data:
            service = data['workloads'].get(ident)
            if service is None:
                raise WorkloadError('unknown_service')
            if force or not service['placements']:
                del data['workloads'][ident]
            else:
                service.update(removing=True, desired='stopped')
                self._event(service, 'wird entfernt (' + actor + ')')
            self._task(data, service['name'] + ' entfernt', ' · '.join(sorted(service['placements'])) or '–', '', actor, status='ok')
        self.kick()
        return {'removed': ident}

    def logs(self, ident, phone=None, lines=100):
        service = self.load()['workloads'].get(ident)
        if service is None:
            raise WorkloadError('unknown_service')
        if type(lines) is not int or not 1 <= lines <= 2000:
            raise WorkloadError('invalid_lines')
        if service['kind'] in ('app', 'program'):
            return {'events': service.get('events', []), 'output': ''}
        phone = phone or next(iter(sorted(service['placements'])), None)
        if phone not in service['placements']:
            raise WorkloadError('no_copy_on_this_phone')
        out = self.phones.sh(phone, BASE + '/rt/busybox tail -n ' + str(lines) + ' ' + BASE + '/wl/' + ident + '/log', 20)
        return {'phone': phone, 'events': service.get('events', []), 'output': out['output']}

    # ---- uploads ------------------------------------------------------------------------

    def store_file(self, name, stream, length):
        """Keep an uploaded file on the controller. Returns its id."""
        if not isinstance(name, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]{0,79}', name):
            raise WorkloadError('invalid_file_name')
        if type(length) is not int or not 0 < length <= MAX_UPLOAD:
            raise WorkloadError('invalid_file_size')
        self.files.mkdir(parents=True, exist_ok=True)
        handle, temp = tempfile.mkstemp(dir=self.files, prefix='.upload-')
        try:
            seen, left = hashlib.sha256(), length
            with os.fdopen(handle, 'wb') as out:
                while left:
                    chunk = stream.read(min(left, 1 << 20))
                    if not chunk:
                        raise WorkloadError('upload_incomplete')
                    seen.update(chunk)
                    out.write(chunk)
                    left -= len(chunk)
            ident = seen.hexdigest()[:16] + '-' + name
            os.replace(temp, self.files / ident)
        finally:
            if os.path.exists(temp):
                os.unlink(temp)
        return {'id': ident, 'bytes': length, 'sha256': seen.hexdigest()}

    def list_files(self):
        if not self.files.is_dir():
            return []
        return [{'id': p.name, 'bytes': p.stat().st_size} for p in sorted(self.files.iterdir()) if FILE_ID.fullmatch(p.name)]

    def delete_file(self, ident):
        if not isinstance(ident, str) or not FILE_ID.fullmatch(ident) or not (self.files / ident).is_file():
            raise WorkloadError('unknown_file')
        used = [s['id'] for s in self.load()['workloads'].values() if s.get('apk') == ident or any(f['file'] == ident for f in s.get('files', []))]
        if used:
            raise WorkloadError('file_in_use')
        (self.files / ident).unlink()
        return {'deleted': ident}

    def local_file(self, reference):
        """Controller path of an upload id, or of an APK that already lies in the cluster folder."""
        if FILE_ID.fullmatch(reference):
            path = self.files / reference
        else:
            path = self.root / reference
        if not path.is_file():
            raise WorkloadError('unknown_file')
        return path

    # ---- catalogue ----------------------------------------------------------------------

    def catalog_entries(self, data=None):
        entries = {}
        if self.catalog_path:
            try:
                for item in json.loads(self.catalog_path.read_text(encoding='utf-8')):
                    entries[item['id']] = item
            except (OSError, ValueError, KeyError, TypeError):
                pass
        entries.update((data or self.load())['catalog'])
        return entries

    def catalog(self):
        data = self.load()
        out = []
        for ident, item in sorted(self.catalog_entries(data).items()):
            services = [s for s in data['workloads'].values() if s.get('appId') == ident and not s.get('removing')]
            running = any(p['state'] == 'running' for s in services for p in s['placements'].values())
            state = 'installed' if running else ('installing' if services else 'available')
            spec = item.get('spec') or {}
            out.append({'id': ident, 'name': item.get('name', ident), 'kind': 'program' if spec.get('kind') == 'program' else ('app' if spec.get('kind') == 'app' else 'docker'),
                        'category': item.get('category', ''), 'desc': item.get('desc', ''),
                        'source': spec.get('image') or ('apk add ' + ' '.join(spec.get('packages') or []) if spec.get('kind') == 'program' else ' '.join(spec.get('command') or []) or spec.get('package', '')),
                        'ramMb': spec.get('ramMb', 0), 'port': spec.get('port'), 'state': state, 'progress': 100 if state == 'installed' else (40 if state == 'installing' else 0)})
        return out

    def catalog_add(self, item, actor):
        if not isinstance(item, dict) or set(item) - {'id', 'name', 'category', 'desc', 'spec'} or not isinstance(item.get('id'), str) or not ID.fullmatch(item['id']):
            raise WorkloadError('invalid_catalog_entry')
        if any(not isinstance(item.get(k, ''), str) or len(item.get(k, '')) > 200 for k in ('name', 'category', 'desc')):
            raise WorkloadError('invalid_catalog_entry')
        normalize(dict(item.get('spec') or {}, id=item['id']))
        with self.state() as data:
            data['catalog'][item['id']] = dict(item, addedBy=actor)
        return {'added': item['id']}

    def catalog_install(self, ident, actor, target='auto', replicas=1):
        item = self.catalog_entries().get(ident)
        if item is None:
            raise WorkloadError('unknown_catalog_entry')
        spec = dict(item['spec'], id=ident, name=item.get('name', ident), appId=ident, desc=item.get('desc', '')[:200])
        if spec.get('kind') != 'program':
            if target not in (None, 'auto'):
                spec['hosts'] = [target]
            else:
                spec['replicas'] = replicas
        return self.create(spec, actor)

    def catalog_remove(self, ident, actor):
        found = [s['id'] for s in self.load()['workloads'].values() if s.get('appId') == ident]
        if not found:
            raise WorkloadError('not_installed')
        for service in found:
            self.remove(service, actor)
        return {'removed': found}

    # ---- the page -----------------------------------------------------------------------

    def page(self):
        """What the dashboard page shows: services, programs in the toolboxes, catalogue, tasks."""
        data = self.load()
        slots = self._slots()
        clock = lambda t: time.strftime('%H:%M:%S', time.localtime(t))
        services, programs = [], []
        for service in sorted(data['workloads'].values(), key=lambda s: s['id']):
            places = service['placements']
            if service['kind'] == 'program':
                done = sorted(p for p, place in places.items() if place['state'] == 'running')
                programs.append({'id': service['id'], 'name': service['name'], 'cmd': 'apk add ' + ' '.join(service['packages']), 'hosts': done,
                                 'progress': round(100 * len(done) / len(places)) if places else 0})
                continue
            hosts = sorted(p for p, place in places.items() if place['state'] in ('running', 'starting', 'pending') and not place.get('retire'))
            running = [p for p in hosts if places[p]['state'] == 'running']
            busy = 'wird entfernt' if service.get('removing') else ('startet' if service['desired'] == 'running' and len(running) < min(service['replicas'], max(1, len(hosts))) else '')
            source = service.get('image') or (service.get('package') if service['kind'] == 'app' else ('apk add ' + ' '.join(service.get('packages') or []) if service['kind'] == 'program' else ' '.join(service.get('command') or [])[:60]))
            services.append({'id': service['id'], 'name': service['name'], 'image': source, 'kind': service['kind'], 'hosts': hosts, 'running': bool(running),
                             'cpu': 0, 'ramMb': round(sum(places[p].get('rssKb', 0) for p in running) / 1024) or service['ramMb'], 'port': service['port'],
                             'replicas': service['replicas'] if service['hosts'] != 'all' else len(hosts), 'autostart': service['autostart'], 'update': False,
                             'appId': service.get('appId', ''), 'busy': busy,
                             'address': ' · '.join(self.addresses(service, slots).values()) or ('startet noch' if service['port'] else ''),
                             'logs': [clock(e['t']) + ' ' + e['text'] for e in service.get('events', [])[-6:]]})
        tasks = [{'id': t['id'], 'time': time.strftime('%H:%M', time.localtime(t['at'])), 'title': t['title'], 'target': t['target'], 'status': t['status'],
                  'progress': t['progress'], 'step': t.get('step', ''), 'ref': t['ref']} for t in data['tasks'][:12]]
        return {'containers': services, 'programs': programs, 'apps': self.catalog(), 'tasks': tasks}

    # ---- phone side ---------------------------------------------------------------------

    def runtime_version(self):
        try:
            return (self.runtime / 'VERSION').read_text(encoding='utf-8').strip()
        except OSError:
            return ''

    def ensure_runtime(self, phone, force=False):
        """Put proot and busybox on a phone and find out whether proot works there."""
        version = self.runtime_version()
        if not version:
            raise WorkloadError('runtime_missing_on_controller')
        known = self.load()['devices'].get(phone) or {}
        if not force and known.get('rt') == version and known.get('proot') is not None and 'clock' in known:
            return known
        abi = self.phones.sh(phone, 'getprop ro.product.cpu.abi', 15)['output'].strip()
        arch = 'aarch64' if abi.startswith('arm64') else ('arm' if abi.startswith('armeabi') else None)
        if arch is None or not (self.runtime / arch).is_dir():
            raise WorkloadError('no_runtime_for_this_phone')
        rt = BASE + '/rt'
        if self.phones.sh(phone, 'cat ' + rt + '/VERSION 2>/dev/null', 15)['output'].strip() != version or force:
            self.phones.sh(phone, 'mkdir -p ' + rt + ' ' + BASE + '/tmp ' + BASE + '/wl', 15)
            for item in sorted((self.runtime / arch).iterdir()):
                self.phones.push(phone, item, rt + '/' + item.name, 120)
            self.phones.sh(phone, 'chmod 755 ' + rt + '/*; echo ' + shlex.quote(version) + ' > ' + rt + '/VERSION', 15)
        probe = self.phones.script(phone, '# cluster probe\nR=' + rt + '\nLD_LIBRARY_PATH=$R PROOT_LOADER=$R/loader PROOT_TMP_DIR=' + BASE +
                                   "/tmp $R/proot -0 -r / /system/bin/sh -c 'exit 7' < /dev/null > /dev/null 2>&1\necho code=$?\n"
                                   'echo clock=$($R/busybox date +%s 2>/dev/null) phone=$(date +%s)\n', 30)
        # The Linux programs we bring use a 64-bit clock. On a 32-bit phone with an old kernel they read
        # nonsense (measured on the Galaxy M13: year 1900), and then every encrypted download fails.
        clocks = re.search(r'clock=(-?\d+) phone=(\d+)', probe['output'])
        record = {'arch': arch, 'rt': version, 'proot': 'code=7' in probe['output'], 'probedAt': int(self.clock()),
                  'clock': bool(clocks) and abs(int(clocks.group(1)) - int(clocks.group(2))) < 86400}
        with self.state() as data:
            data['devices'][phone] = dict(data['devices'].get(phone) or {}, **record)
        return record

    def _guest_script(self, root, workdir, argv, env, bind=None, pidfile=None, log=None):
        """The launcher that enters an unpacked image with proot.

        Many images send their logs to /dev/stderr and /dev/stdout by opening those paths
        again. On Android that open is refused when the stream is a file (measured with
        nginx: "Permission denied"), so the service's log file is bound over both names.
        """
        rt = BASE + '/rt'
        lines = ['R=' + rt]
        if pidfile:
            lines.append('echo $$ > ' + pidfile)
        lines += ['export LD_LIBRARY_PATH=$R PROOT_LOADER=$R/loader PROOT_TMP_DIR=' + BASE + '/tmp',
                  '[ -f $R/loader32 ] && export PROOT_LOADER_32=$R/loader32', 'unset LD_PRELOAD']
        merged = dict({'PATH': GUEST_PATH, 'HOME': '/root'}, **env)
        lines += ['export ' + key + '=' + shlex.quote(value) for key, value in sorted(merged.items())]
        binds = ' -b /dev -b /proc -b /sys' + (' -b ' + bind + ':/data' if bind else '')
        if log:
            binds += ' -b ' + log + ':/dev/stderr! -b ' + log + ':/dev/stdout!'
        tail = ' '.join(shlex.quote(a) for a in argv) if argv else '"$@"'
        lines.append('exec $R/proot -0 --link2symlink --kill-on-exit -r ' + root + binds + ' -w ' + shlex.quote(workdir) + ' ' + tail)
        return '\n'.join(lines) + '\n'

    def _push_text(self, phone, text, remote):
        handle, temp = tempfile.mkstemp(prefix='cluster-', suffix='.sh')
        try:
            with os.fdopen(handle, 'w', encoding='utf-8', newline='\n') as out:
                out.write(text)
            self.phones.push(phone, temp, remote, 60)
        finally:
            os.unlink(temp)

    def _unpack_image(self, phone, image, target, arch, refresh=False):
        """Bring an image's file system to `target` on the phone. Returns the image's configuration."""
        bb = BASE + '/rt/busybox'
        again = refresh and (image, arch) not in self._refreshed
        try:
            got = self.fetch_image(image, arch, self.images, refresh=again)
        except oci_image.ImageError as exc:
            raise WorkloadError(str(exc)) from exc
        if again:
            self._refreshed.add((image, arch))
        marker = self.phones.sh(phone, 'cat ' + target + '/.image 2>/dev/null', 15)['output'].strip()
        if marker != got['digest']:
            self.phones.sh(phone, bb + ' rm -rf ' + target + '; mkdir -p ' + target, 300)
            self.phones.push(phone, got['tar'], target + '.tar', 1800)
            gateway = "$(ip route get 1.1.1.1 2>/dev/null | sed -n 's/.* via \\([0-9.]*\\) .*/\\1/p' | head -1)"
            out = self.phones.script(phone, '# cluster unpack\n' + bb + ' tar -xf ' + target + '.tar -C ' + target + ' < /dev/null; code=$?\nrm -f ' + target + '.tar\n'
                                     'mkdir -p ' + target + '/etc ' + target + '/tmp ' + target + '/root ' + target + '/data\n'
                                     'g=' + gateway + '\n{ [ -n "$g" ] && echo "nameserver $g"; echo "nameserver 1.1.1.1"; } > ' + target + '/etc/resolv.conf\n'
                                     '[ -s ' + target + '/etc/hosts ] || echo "127.0.0.1 localhost" > ' + target + '/etc/hosts\n'
                                     '[ $code -eq 0 ] && echo ' + shlex.quote(got['digest']) + ' > ' + target + '/.image\necho unpack=$code\n', 1800)
            if 'unpack=0' not in out['output']:
                raise WorkloadError('unpack_failed')
        return got['config']

    def toolbox(self, phone):
        """Make sure the Linux toolbox exists on a phone. Returns its launcher path."""
        device = self.ensure_runtime(phone)
        if not device.get('proot'):
            raise WorkloadError('phone_cannot_run_linux_roots')
        box = BASE + '/toolbox'
        old_clock = not device.get('clock')
        image = TOOLBOX_IMAGE_OLD_CLOCK if old_clock else TOOLBOX_IMAGE
        self._unpack_image(phone, image, box + '/rootfs', device['arch'])
        if old_clock:
            # Its certificate list is from 2020; packages are signed themselves, so plain http is enough for the archive.
            self.phones.sh(phone, BASE + "/rt/busybox sed -i 's/https:/http:/' " + box + '/rootfs/etc/apk/repositories', 15)
        self.phones.sh(phone, 'mkdir -p ' + box + '/home ' + box + '/.programs', 15)
        self._push_text(phone, self._guest_script(box + '/rootfs', '/root', None, {}, bind=box + '/home'), box + '/enter.sh')
        with self.state() as data:
            data['devices'].setdefault(phone, {}).update(toolbox=True, toolboxImage=image)
        return box + '/enter.sh'

    def toolbox_exec(self, phone, command, timeout=60):
        """Run a command line in the phone's Linux toolbox (Alpine; `apk add` works)."""
        reason = phone_exec.refusal(command, self.phones.never_wake(phone))
        if reason or type(timeout) is not int or not 1 <= timeout <= 900:
            raise WorkloadError('refused_' + (reason or 'timeout_out_of_range'))
        known = self.load()['devices'].get(phone) or {}
        if known.get('proot') is None:
            known = self.ensure_runtime(phone)
        if not known.get('proot'):
            return self._busybox_exec(phone, command, timeout)
        enter = BASE + '/toolbox/enter.sh'
        if not known.get('toolbox') or known.get('toolboxImage') != (TOOLBOX_IMAGE if known.get('clock') else TOOLBOX_IMAGE_OLD_CLOCK):
            enter = self.toolbox(phone)       # also when the phone still has the toolbox of the other kind
        line = 'sh ' + enter + ' /bin/sh -c ' + shlex.quote(command) + ' < /dev/null'
        out = self.phones.sh(phone, line, timeout)
        if out['exit'] and 'enter.sh' in out['output'] and 'No such file' in out['output']:
            self.toolbox(phone)
            out = self.phones.sh(phone, line, timeout)
        return out

    def _busybox_exec(self, phone, command, timeout):
        """The Linux environment of a phone that cannot run a Linux root (Samsung refuses what proot
        needs): the static busybox with all its tools on the path and a folder of its own.
        No package manager, but sh, wget, nc, awk, sed, tar, vi and some 300 more."""
        tools, home = BASE + '/bb', BASE + '/bbhome'
        line = ('[ -x ' + tools + '/sh ] || { mkdir -p ' + tools + ' ' + home + ' && ' + BASE + '/rt/busybox --install -s ' + tools + ' && ln -sf ' + BASE + '/rt/busybox ' + tools + '/busybox; }; cd ' + home +
                ' && PATH=' + tools + ':$PATH HOME=' + home + ' ' + tools + '/sh -c ' + shlex.quote(command) + ' < /dev/null')
        return dict(self.phones.sh(phone, line, timeout), environment='busybox')

    def _start(self, service, phone, place):
        """Bring one copy up. Returns the new placement fields."""
        ident, kind = service['id'], service['kind']
        fresh = bool(service.get('refresh'))
        if kind == 'app':
            if fresh or place['state'] == 'pending' or not self.phones.app_installed(phone, service['package']):
                self.phones.install(phone, self.local_file(service['apk']))
            start = service['start']
            if start['type'] != 'none':
                if place.get('redo'):
                    self.phones.stop_app(phone, service['package'])
                self.phones.start_app(phone, service['package'], start.get('component'), service=start['type'] == 'service')
            return {'state': 'running'}
        device = self.ensure_runtime(phone)
        if kind == 'program':
            enter = self.toolbox(phone)
            out = self.phones.sh(phone, 'sh ' + enter + ' /bin/sh -c ' + shlex.quote('apk add --no-cache ' + ('-u ' if fresh else '') + ' '.join(service['packages'])) + ' < /dev/null', 900)
            if out['exit']:
                last = out['output'].strip().splitlines()[-1].strip()[:160] if out['output'].strip() else ''
                raise WorkloadError('package_install_failed' + (': ' + last if last else ''))
            self.phones.sh(phone, 'echo ' + shlex.quote(' '.join(service['packages'])) + ' > ' + BASE + '/toolbox/.programs/' + ident, 15)
            return {'state': 'running'}
        home = BASE + '/wl/' + ident
        self._stop(service, phone)
        self.phones.sh(phone, 'mkdir -p ' + home + '/vol ' + home + '/files', 15)
        env = dict(service['env'])
        if kind == 'container':
            if not device.get('proot'):
                raise WorkloadError('phone_cannot_run_linux_roots')
            config = self._unpack_image(phone, service['image'], home + '/rootfs', device['arch'], refresh=fresh)
            entry = service['entrypoint'] if service['entrypoint'] is not None else config['entrypoint']
            argv = list(entry) + list(service['command'] if service['command'] is not None else config['cmd'])
            if not argv:
                raise WorkloadError('image_has_no_command')
            env = dict(config['env'], **env)
            launcher = '# cluster run ' + ident + '\ncd ' + home + '\n' + self._guest_script(home + '/rootfs', service['workdir'] or config['workdir'], argv, env, bind=home + '/vol', pidfile=home + '/pid', log=home + '/log')
            where = home + '/vol/'
        else:
            exports = ''.join('export ' + k + '=' + shlex.quote(v) + '\n' for k, v in sorted(env.items()))
            launcher = ('# cluster run ' + ident + '\necho $$ > ' + home + '/pid\ncd ' + home + '/files\nexport PATH=' + BASE + '/rt:$PATH HOME=' + home + '/files\n' + exports +
                        'exec ' + ' '.join(shlex.quote(a) for a in service['command']) + '\n')
            where = home + '/files/'
        for item in service['files']:
            remote = where + item['dest']
            if '/' in item['dest']:
                self.phones.sh(phone, 'mkdir -p ' + shlex.quote(remote.rsplit('/', 1)[0]), 15)
            self.phones.push(phone, self.local_file(item['file']), remote, 900)
            self.phones.sh(phone, 'chmod ' + item['mode'] + ' ' + shlex.quote(remote), 15)
        self._push_text(phone, launcher, home + '/run.sh')
        bb = BASE + '/rt/busybox'
        out = self.phones.script(phone, '# cluster start ' + ident + '\nW=' + home + '\n[ -f $W/log ] && mv -f $W/log $W/log.1\nrm -f $W/pid\n' +
                                 bb + ' nohup ' + bb + ' setsid sh $W/run.sh > $W/log 2>&1 < /dev/null &\n'
                                 'sleep 2\np=$(cat $W/pid 2>/dev/null)\nif [ -n "$p" ] && kill -0 $p 2>/dev/null; then echo started=$p; else echo started=none; ' + bb + ' tail -n 3 $W/log; fi\n', 60)
        match = re.search(r'started=(\d+)', out['output'])
        if not match:
            said = [l.strip() for l in out['output'].splitlines() if l.strip() and not l.startswith('started=')]
            raise WorkloadError('ended_at_once' + (': ' + ' | '.join(said[-2:])[:200] if said else ''))
        return {'state': 'starting', 'pid': int(match.group(1))}

    def _stop(self, service, phone):
        if service['kind'] == 'app':
            self.phones.stop_app(phone, service['package'])
            return
        if service['kind'] == 'program':
            return
        home, bb = BASE + '/wl/' + service['id'], BASE + '/rt/busybox'
        self.phones.script(phone, '# cluster stop ' + service['id'] + '\nW=' + home + '\np=$(cat $W/pid 2>/dev/null)\nif [ -n "$p" ]; then\n'
                           '  kill -TERM -$p 2>/dev/null || kill -TERM $p 2>/dev/null\n  i=0; while kill -0 $p 2>/dev/null && [ $i -lt 6 ]; do sleep 1; i=$((i+1)); done\n'
                           '  kill -KILL -$p 2>/dev/null; kill -KILL $p 2>/dev/null\n  for q in $(' + bb + ' pgrep -s $p 2>/dev/null); do kill -KILL $q 2>/dev/null; done\n  rm -f $W/pid\nfi\necho stopped\n', 60)

    def _remove(self, service, phone):
        self._stop(service, phone)
        if service['kind'] == 'app':
            if self.phones.app_installed(phone, service['package']):
                self.phones.uninstall(phone, service['package'])
        elif service['kind'] == 'program':
            self.phones.sh(phone, 'sh ' + BASE + '/toolbox/enter.sh /bin/sh -c ' + shlex.quote('apk del ' + ' '.join(service['packages'])) + ' < /dev/null; rm -f ' + BASE + '/toolbox/.programs/' + service['id'], 600)
        else:
            out = self.phones.sh(phone, BASE + '/rt/busybox rm -rf ' + BASE + '/wl/' + service['id'], 600)
            if out['exit']:
                raise WorkloadError('folder_not_removed')

    def observe(self, phone, services):
        """Ask one phone about all its copies with one call. Returns {service id: (state, pid, rss kB)}."""
        lines = ['# cluster observe', 'B=' + BASE, 'R=$B/rt']
        for service in services:
            ident = service['id']
            if service['kind'] in ('container', 'process'):
                lines.append('p=$(cat $B/wl/' + ident + '/pid 2>/dev/null); if [ -n "$p" ] && kill -0 $p 2>/dev/null; then r=0; for q in $($R/busybox pgrep -s $p 2>/dev/null); do '
                             "v=$(awk '/^VmRSS:/{print $2}' /proc/$q/status 2>/dev/null); r=$((r+${v:-0})); done; echo \"seen " + ident + ' up $p $r"; else echo "seen ' + ident + ' down 0 0"; fi')
            elif service['kind'] == 'app':
                check = 'pidof ' + service['package'] + ' > /dev/null' if service['start']['type'] != 'none' else 'pm path ' + service['package'] + ' | grep -q package:'
                lines.append('if ' + check + '; then echo "seen ' + ident + ' up 0 0"; else echo "seen ' + ident + ' down 0 0"; fi')
            else:
                lines.append('if [ -f $B/toolbox/.programs/' + ident + ' ]; then echo "seen ' + ident + ' up 0 0"; else echo "seen ' + ident + ' down 0 0"; fi')
        lines.append('echo observed')
        out = self.phones.script(phone, '\n'.join(lines) + '\n', 40)
        if 'observed' not in out['output']:
            raise phone_exec.ExecError('adb_failed', 'observe incomplete')
        found = {}
        for line in out['output'].splitlines():
            parts = line.split()
            if len(parts) == 5 and parts[0] == 'seen' and parts[3].isdigit() and parts[4].isdigit():
                found[parts[1]] = (parts[2], int(parts[3]), int(parts[4]))
        return found

    def healthy(self, service, phone):
        """Does the copy's port answer from the controller?"""
        health = service['health']
        if health['type'] == 'process':
            return True
        try:
            host = self.phones.host(phone)
            if health['type'] == 'tcp':
                self.connect((host, service['port']), 4).close()
                return True
            with self.urlopen('http://' + host + ':' + str(service['port']) + health['path'], timeout=5) as answer:
                return answer.status < 500
        except Exception:      # any failure to answer is the same finding: not healthy
            return False

    def port_taken(self, phone, port):
        """Does something on the phone already answer on this port?"""
        try:
            self.connect((self.phones.host(phone), port), 3).close()
            return True
        except Exception:      # no answer, whatever the reason, means the port is free for us
            return False

    def candidates(self, service, data, online, count):
        """Phones that may take another copy, best first."""
        if count <= 0:
            return []
        try:
            busy = set(self.busy())
        except Exception:      # the hint is optional; without it every phone counts as free
            busy = set()
        load = {}
        for other in data['workloads'].values():
            for phone, place in other.get('placements', {}).items():
                if place['state'] in ('running', 'starting', 'pending'):
                    load[phone] = load.get(phone, 0) + 1
        found = []
        for phone in sorted(online):
            if phone in service['placements'] or phone in service['exclude']:
                continue
            clock_wrong = False
            try:
                if service['kind'] in ('container', 'program'):
                    device = self.ensure_runtime(phone)
                    if not device.get('proot'):
                        continue
                    clock_wrong = not device.get('clock')      # programs get an older toolbox there; containers go elsewhere first
                free = self.phones.info(phone).get('memory_available_bytes')
            except (phone_exec.ExecError, WorkloadError):
                continue
            if service['hosts'] != 'all' and (free is None or free < (service['ramMb'] + RESERVE_MB) * 1024 * 1024):
                continue
            if service.get('port') and self.port_taken(phone, service['port']):
                continue      # something else listens there already, on a model phone its own server on 8080
            found.append((clock_wrong, phone in busy, load.get(phone, 0), -(free or 0), phone))
        return [item[4] for item in sorted(found)[:count]]

    # ---- reconcile ----------------------------------------------------------------------

    def reconcile(self, max_actions=6):
        """One pass: look at the phones, decide, act. Returns a short result word."""
        try:
            guard = self.lock(self.path.with_name('.workloads-reconcile.lock'), 0)
            guard.__enter__()
        except TimeoutError:
            return 'other_process_is_reconciling'
        try:
            result = self._pass(max_actions)
        except Exception as exc:      # a pass must never take the calling loop down with it
            result = 'error: ' + type(exc).__name__ + ': ' + str(exc)[:120]
        finally:
            guard.__exit__(None, None, None)
        self.last_pass = {'at': int(self.clock()), 'result': result, 'actions': self._actions}
        return result

    def _pass(self, max_actions):
        self._actions = 0
        self._refreshed = set()
        data = self.load()
        now = int(self.clock())
        if not data['workloads']:
            if now - self._stray_look >= STRAY_SECONDS:
                # With no service left, a folder on a phone can still be waiting to be cleaned away.
                self._sweep(data, {name for name in self.phones.slots() if self.phones.state(name) == 'online'}, now)
            return 'nothing_to_do'
        slots = self.phones.slots()
        online = {name for name in slots if self.phones.state(name) == 'online'}
        seen = {}
        for phone in sorted(online):
            mine = [s for s in data['workloads'].values() if phone in s.get('placements', {})]
            if not mine:
                continue
            try:
                found = self.observe(phone, mine)
            except phone_exec.ExecError:
                online.discard(phone)        # attached but not answering counts as not there for this pass
                continue
            for service in mine:
                state, pid, rss = found.get(service['id'], (None, 0, 0))
                if state == 'up' and service['kind'] in ('container', 'process') and service['placements'][phone]['state'] in ('running', 'starting') and not self.healthy(service, phone):
                    state = 'unhealthy'
                seen[(service['id'], phone)] = (state, pid, rss)
        todo = []
        for ident, service in data['workloads'].items():
            mine = {phone: seen[(ident, phone)][0] for phone in service.get('placements', {}) if (ident, phone) in seen}
            for phone, place in service.get('placements', {}).items():
                if (ident, phone) in seen and seen[(ident, phone)][0] == 'up':
                    place['pid'], place['rssKb'] = seen[(ident, phone)][1] or place.get('pid'), seen[(ident, phone)][2]
            for action, phone in plan(service, mine, online, now, lambda n, s=service: self.candidates(s, data, online, n)):
                todo.append((ident, action, phone))
        # Written down before any phone is touched: if this program stops in the middle of a start,
        # the next pass finds the copy in the state and takes it over. (Measured without this: a
        # restart of the program during a start left a copy running that nothing knew about.)
        if todo:
            self._commit(data, {}, now)
        done = 0
        results = {}
        for ident, action, phone in todo:
            service = data['workloads'][ident]
            if action == 'drop':
                results[(ident, phone)] = ('drop', None, '')
                continue
            if done >= max_actions:
                continue
            done += 1
            place = service['placements'].get(phone, {})
            try:
                if action == 'start':
                    results[(ident, phone)] = ('start', self._start(service, phone, place), '')
                elif action == 'stop':
                    self._stop(service, phone)
                    results[(ident, phone)] = ('stop', {'state': 'stopped'}, '')
                else:
                    self._remove(service, phone)
                    results[(ident, phone)] = ('remove', None, '')
            except (phone_exec.ExecError, WorkloadError, OSError) as exc:
                detail = getattr(exc, 'detail', '')
                results[(ident, phone)] = (action, 'error', (str(exc) + (': ' + detail if detail else ''))[:240])
        self._commit(data, results, now)
        self._actions = len(todo)
        self._sweep(data, online, now)
        return 'ok: %d services, %d phones, %d actions' % (len(data['workloads']), len(online), done)

    def _sweep(self, data, online, now):
        """Remove service folders on the phones that no service in the state claims.

        They can be left by a forced removal while the phone was away, or by a removal that
        failed half way. A folder must be unclaimed at two looks STRAY_SECONDS apart.
        """
        if now - self._stray_look < STRAY_SECONDS:
            return
        self._stray_look = now
        seen = set()
        for phone in sorted(online):
            try:
                listing = self.phones.sh(phone, 'ls ' + BASE + '/wl 2>/dev/null', 15)['output'].split()
            except phone_exec.ExecError:
                continue
            claimed = {ident for ident, service in data['workloads'].items() if phone in service.get('placements', {})}
            for name in listing:
                if not ID.fullmatch(name) or name in claimed:
                    continue
                seen.add((phone, name))
                first = self._strays.setdefault((phone, name), now)
                if now - first < STRAY_SECONDS:
                    continue
                try:
                    self._remove({'id': name, 'kind': 'process'}, phone)
                except (phone_exec.ExecError, WorkloadError):
                    continue
                self._strays.pop((phone, name), None)
                with self.state() as live:
                    self._task(live, 'Verwaiste Kopie entfernt: ' + name, phone, '', 'cluster', status='ok')
        for key in [k for k in self._strays if k not in seen and k[0] in online]:
            del self._strays[key]

    def _commit(self, planned, results, now):
        """Write what this pass saw and did into the state as it is now (requests may have come in meanwhile)."""
        with self.state() as data:
            for ident, service in planned['workloads'].items():
                live = data['workloads'].get(ident)
                if live is None:
                    continue
                for phone, place in service.get('placements', {}).items():
                    current = live['placements'].get(phone)
                    if current is None:
                        live['placements'][phone] = current = place
                    else:
                        if place['state'] != current['state'] and place['state'] in ('failed', 'lost'):
                            self._event(live, phone + ': ' + (place.get('error') or place['state']))
                        for key in ('state', 'since', 'seen', 'error', 'fails', 'retryAt', 'pid', 'rssKb', 'unhealthy'):
                            if key in place:
                                current[key] = place[key]
                        if place.get('retire'):
                            current['retire'] = True
            for (ident, phone), (action, outcome, error) in results.items():
                live = data['workloads'].get(ident)
                if live is None:
                    continue
                if action == 'drop':
                    if live.get('removing') and not live['placements']:
                        del data['workloads'][ident]
                    continue
                place = live['placements'].get(phone)
                if place is None:
                    continue
                if outcome == 'error':
                    self._event(live, phone + ': ' + {'start': 'Start', 'stop': 'Stopp', 'remove': 'Entfernen'}[action] + ' fehlgeschlagen – ' + error)
                    if action == 'start':
                        place.update(state='failed', error=error, fails=place.get('fails', 0) + 1, since=now)
                        place['retryAt'] = now + retry_delay(place['fails'])
                        place.pop('redo', None)
                        self._task_done(data, ident, False, error[:80])
                    continue
                if action == 'start':
                    place.update(outcome, since=now, error='')
                    for key in ('redo', 'unhealthy'):
                        place.pop(key, None)
                    self._event(live, phone + ': gestartet')
                    if not any(p.get('redo') or p['state'] == 'pending' for p in live['placements'].values()):
                        live.pop('refresh', None)
                        self._task_done(data, ident, True)
                elif action == 'stop':
                    place.update(state='stopped', since=now, pid=None, rssKb=0)
                    self._event(live, phone + ': gestoppt')
                else:
                    del live['placements'][phone]
                    self._event(live, phone + ': entfernt')
                    if live.get('removing') and not live['placements']:
                        del data['workloads'][ident]
                    else:
                        self._task_done(data, ident, True)

    def loop(self, stop=None, interval=20):
        """Reconcile every `interval` seconds, and at once after a request."""
        while stop is None or not stop.is_set():
            # After a pass that had work, look again soon: a started copy is confirmed by the next look.
            self.wake.wait(5 if self.last_pass.get('actions') else interval)
            self.wake.clear()
            self.reconcile()
