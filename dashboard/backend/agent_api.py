"""The agents' interface to the cluster: who is calling, what each path does, what is written down.

Two HTTP servers hand their requests to `Api.handle`: the dashboard (port 47832) and the
standby service (port 47833). Everything here works without the dashboard's process, so the
phones and the services on them stay controllable while the dashboard is down.

A caller names itself in the header `X-Cluster-Actor`. That is a label for the journal and
for coordination, as in the fleet tool and in Herdr; it is not a secret. The network is the
operator's own, and he does not want keys on services that only his machines can reach.
A request that carries an `Origin` header comes from a web page and is turned away, and a
page on another site cannot send the actor header at all without asking first.
"""
import concurrent.futures
import json
import os
import re
import subprocess
import tempfile
import urllib.parse
from pathlib import Path

import phone_exec
import workloads

PREFIX = '/api/agent'
HEADER = 'X-Cluster-Actor'
DEFAULT_ACTORS = ('jarvis', 'codex', 'pricebot', 'helper', 'claude-desktop', 'hermes', 'operator')
ACTOR = re.compile(r'[a-z][a-z0-9-]{1,31}')
MAX_JSON = 65536
MAX_DOWNLOAD = 32 * 1024 * 1024
UNITS = {'dashboard': 'phone-dashboard.service', 'agent-api': 'phone-agent-api.service'}
# Apps that keep a phone in the cluster or reachable; stopping or removing one needs "force".
PROTECTED_PACKAGES = {'com.distai.app', 'com.herd.phoneagent', 'com.termux', 'com.tailscale.ipn', 'com.google.android.gms'}

ROUTES = [
    ('GET', '/api/agent', 'this list'),
    ('GET', '/api/agent/devices[?live=1]', 'the phones: state, abilities, services on them; live=1 also reads memory, battery and storage now'),
    ('GET', '/api/agent/devices/{phone}', 'one phone, read now'),
    ('POST', '/api/agent/devices/{phone}/shell', 'run a command as the adb shell user: {"cmd": "...", "timeout": 30}'),
    ('POST', '/api/agent/devices/{phone}/linux', 'run a command in the phone\'s Linux toolbox (Alpine, apk add works): {"cmd": "...", "timeout": 60}'),
    ('GET', '/api/agent/devices/{phone}/apps[?all=1]', 'installed packages (third party; all=1 for every package)'),
    ('POST', '/api/agent/devices/{phone}/apps', 'install an APK: {"file": "<upload id>"} or {"path": "apk/Some.apk"}'),
    ('POST', '/api/agent/devices/{phone}/apps/{package}/start', 'start an app: {} for its launcher, {"component": "pkg/.Cls"}, or {"component": "...", "service": true}'),
    ('POST', '/api/agent/devices/{phone}/apps/{package}/stop', 'force-stop an app; {"force": true} for a protected one'),
    ('DELETE', '/api/agent/devices/{phone}/apps/{package}[?force=1]', 'uninstall an app'),
    ('GET', '/api/agent/devices/{phone}/logcat[?lines=200]', 'the newest log lines'),
    ('GET', '/api/agent/devices/{phone}/file?path=/...', 'download a file from the phone (up to 32 MB)'),
    ('PUT', '/api/agent/devices/{phone}/file?path=/...', 'upload the request body to a path on the phone'),
    ('POST', '/api/agent/devices/{phone}/screen', '{"on": false} switches the display off; on is refused for phones on the never-wake list'),
    ('POST', '/api/agent/devices/{phone}/probe', 'put the runtime on the phone again and test whether Linux roots work there'),
    ('GET', '/api/agent/files', 'files uploaded to the controller'),
    ('PUT', '/api/agent/files/{name}', 'upload the request body; the answer holds the id to use in a service or an install'),
    ('DELETE', '/api/agent/files/{id}', 'delete an upload that no service uses'),
    ('GET', '/api/agent/services', 'services on the phones with their copies'),
    ('POST', '/api/agent/services', 'create a service: kind container | process | app | program (see AGENT-API.md for the fields)'),
    ('GET', '/api/agent/services/{id}', 'one service'),
    ('DELETE', '/api/agent/services/{id}[?force=1]', 'stop it everywhere and remove it; force forgets copies on phones that are away'),
    ('POST', '/api/agent/services/{id}/start|stop|restart|update', 'what the word says; update fetches the image again'),
    ('POST', '/api/agent/services/{id}/scale', '{"replicas": 2}'),
    ('POST', '/api/agent/services/{id}/move', '{"from": "PhoneA", "to": "PhoneB"}'),
    ('POST', '/api/agent/services/{id}/autostart', '{"on": true}'),
    ('GET', '/api/agent/services/{id}/logs[?phone=X&lines=100]', 'output of one copy and the service\'s events'),
    ('GET', '/api/agent/catalog', 'ready-made services'),
    ('POST', '/api/agent/catalog', 'add an entry: {"id", "name", "category", "desc", "spec": {...}}'),
    ('POST', '/api/agent/catalog/{id}/install', '{"target": "auto" | "<phone>", "replicas": 1}'),
    ('POST', '/api/agent/catalog/{id}/remove', 'remove the services made from this entry'),
    ('GET', '/api/agent/tasks', 'what was asked for lately and how it went'),
    ('GET', '/api/agent/journal[?limit=100]', 'who did what'),
    ('POST', '/api/agent/reconcile', 'look at all services now instead of at the next round'),
    ('POST', '/api/agent/control/{dashboard|agent-api}/restart', 'restart one of the two programs on the controller'),
]
CLUSTER_ROUTES = [
    ('GET', '/api/health', 'is the dashboard up'),
    ('GET', '/api/ui/snapshot', 'everything the page shows: phones, models, rules, load balancer, services'),
    ('GET', '/api/cluster/state', 'the model that is split over several phones'),
    ('GET', '/api/pool/state', 'the model that runs as whole copies'),
    ('GET', '/api/cluster/catalog', 'model files on the phones'),
    ('POST', '/api/chat', 'ask a model: {"device_id": "<phone that leads the model>", "messages": [...], "max_tokens": 128}'),
    ('POST', '/api/ui/action', 'everything the page can do: {"type": "model.load", "payload": {"id": "<file>.gguf"}} and model.unload, '
                               'model.setMode, lb.setStrategy, rule.toggle, schedule.toggle, device.setMode, device.failTest, herdr.send'),
    ('POST', '/api/pool/start', '{"model_id": "<file>.gguf", "copies": 3}; /api/pool/stop likewise'),
    ('POST', '/api/cluster/plan', 'plan a split; /api/cluster/start, /stop and /recover act on it'),
]


class Refused(Exception):
    def __init__(self, status, error, **more):
        super().__init__(error)
        self.status = status
        self.body = dict({'error': error}, **more)


class Download:
    """A file to send back as it is."""

    def __init__(self, data, name):
        self.data = data
        self.name = name


class Api:
    def __init__(self, phones, services, journal, actors=None, protected=None, here='dashboard', journal_path=None, cluster_up=None,
                 runner=subprocess.run):
        self.phones = phones
        self.services = services
        self.journal = journal
        self._actors = actors or (lambda: set(DEFAULT_ACTORS))
        self.protected = protected or (lambda package: False)
        self.here = here
        self.journal_path = Path(journal_path) if journal_path else None
        self.cluster_up = cluster_up or (lambda: None)
        self.runner = runner

    # ---- who is calling -----------------------------------------------------------------

    def actor(self, headers):
        """The caller's name, or None when the request does not come from a known agent."""
        name = (headers.get(HEADER) or '').strip().lower()
        if headers.get('Origin') or not ACTOR.fullmatch(name):
            return None
        try:
            known = set(self._actors())
        except (OSError, ValueError, TypeError):
            known = set(DEFAULT_ACTORS)
        return name if name in known else None

    def note(self, actor, phone, action, status):
        try:
            self.journal(actor, phone or '-', 'agent:' + action, status)
        except (OSError, ValueError):
            pass       # a full disk must not turn a finished action into a failed one

    # ---- one request --------------------------------------------------------------------

    def handle(self, method, target, headers, length=0, stream=None):
        """Answer one request. Returns (status, body) where body is JSON-able or a Download."""
        parts = urllib.parse.urlsplit(target)
        query = {k: v[-1] for k, v in urllib.parse.parse_qs(parts.query).items()}
        path = parts.path.rstrip('/')
        if not path.startswith(PREFIX):
            return 404, {'error': 'not_found'}
        actor = self.actor(headers)
        if actor is None:
            return 401, {'error': 'actor_required', 'hint': 'send the header ' + HEADER + ' with your name', 'known': sorted(self._safe_actors())}
        words = [urllib.parse.unquote(w) for w in path[len(PREFIX):].split('/') if w]
        phone = words[1] if len(words) > 1 and words[0] == 'devices' else None
        summary = method + ' ' + '/'.join(words[:4])
        try:
            status, body = self._route(method, words, query, actor, headers, length, stream)
        except Refused as exc:
            status, body = exc.status, exc.body
        except phone_exec.ExecError as exc:
            status = {'unknown_device': 404, 'timeout': 504}.get(exc.code, 409)
            body = {'error': exc.code}
            if exc.detail:
                body['reason'] = exc.detail
        except workloads.WorkloadError as exc:
            word = str(exc)
            status = 400 if word.startswith(('invalid_', 'unknown_field_')) else (404 if word.startswith('unknown_') else 409)
            body = {'error': word}
        if method != 'GET':
            self.note(actor, phone, summary, str(status))
        return status, body

    def _safe_actors(self):
        try:
            return set(self._actors())
        except (OSError, ValueError, TypeError):
            return set(DEFAULT_ACTORS)

    @staticmethod
    def _json(length, stream, allowed, required=()):
        if type(length) is not int or not 0 <= length <= MAX_JSON:
            raise Refused(400, 'invalid_request')
        try:
            data = json.loads(stream.read(length)) if length else {}
        except (ValueError, OSError) as exc:
            raise Refused(400, 'invalid_request') from exc
        if not isinstance(data, dict) or (allowed is not None and set(data) - set(allowed)) or any(k not in data for k in required):
            raise Refused(400, 'invalid_request', **({'fields': sorted(allowed), 'required': sorted(required)} if allowed is not None else {}))
        return data

    @staticmethod
    def _number(query, key, default):
        try:
            return int(query.get(key, default))
        except ValueError as exc:
            raise Refused(400, 'invalid_' + key) from exc

    def _route(self, method, words, query, actor, headers, length, stream):
        if not words:
            if method != 'GET':
                raise Refused(405, 'method_not_allowed')
            return 200, self.index(actor)
        head, rest = words[0], words[1:]
        if head == 'devices':
            return self._devices(method, rest, query, actor, length, stream)
        if head == 'files':
            return self._files(method, rest, length, stream)
        if head == 'services':
            return self._services(method, rest, query, actor, length, stream)
        if head == 'catalog':
            return self._catalog(method, rest, actor, length, stream)
        if head == 'tasks' and method == 'GET' and not rest:
            return 200, {'tasks': self.services.load()['tasks']}
        if head == 'journal' and method == 'GET' and not rest:
            return 200, {'entries': self.read_journal(self._number(query, 'limit', 100))}
        if head == 'reconcile' and method == 'POST' and not rest:
            self.services.kick()
            return 202, {'accepted': True, 'last': self.services.last_pass}
        if head == 'control' and method == 'POST' and len(rest) == 2 and rest[1] == 'restart':
            return self._restart(rest[0])
        raise Refused(404, 'not_found')

    # ---- the list of everything ---------------------------------------------------------

    def index(self, actor):
        return {'name': 'phone cluster agent interface', 'version': 1, 'you': actor, 'served_by': self.here,
                'dashboard_up': self.cluster_up(), 'header': HEADER,
                'phones': sorted(n for n, t in self.phones.slots().items() if t),
                'routes': [{'method': m, 'path': p, 'what': w} for m, p, w in ROUTES],
                'dashboard_routes': [{'method': m, 'path': p, 'what': w} for m, p, w in CLUSTER_ROUTES],
                'rules': ['A phone is never restarted and its wireless adb link is never cut through this interface.',
                          'A phone on the never-wake list never gets a command that switches its display on.',
                          'Services are things that keep running; for a single command use shell or linux.',
                          'Linux roots and containers run under proot: no root, no own network, no ports below 1024.'],
                'reconcile': self.services.last_pass}

    # ---- phones -------------------------------------------------------------------------

    def _devices(self, method, rest, query, actor, length, stream):
        if not rest:
            if method != 'GET':
                raise Refused(405, 'method_not_allowed')
            return 200, {'devices': self.devices(query.get('live') == '1')}
        phone = rest[0]
        if phone not in self.phones.slots():
            raise Refused(404, 'unknown_device')
        if len(rest) == 1:
            if method != 'GET':
                raise Refused(405, 'method_not_allowed')
            return 200, dict(self.phones.info(phone), **self._abilities(phone))
        what = rest[1]
        if what == 'shell' and method == 'POST' and len(rest) == 2:
            data = self._json(length, stream, ('cmd', 'timeout'), ('cmd',))
            return 200, self.phones.agent_shell(phone, data['cmd'], data.get('timeout', 30))
        if what == 'linux' and method == 'POST' and len(rest) == 2:
            data = self._json(length, stream, ('cmd', 'timeout'), ('cmd',))
            return 200, self.services.toolbox_exec(phone, data['cmd'], data.get('timeout', 60))
        if what == 'logcat' and method == 'GET' and len(rest) == 2:
            return 200, self.phones.logcat(phone, self._number(query, 'lines', 200))
        if what == 'screen' and method == 'POST' and len(rest) == 2:
            data = self._json(length, stream, ('on',), ('on',))
            if type(data['on']) is not bool:
                raise Refused(400, 'invalid_request')
            self.phones.screen(phone, data['on'])
            return 200, {'screen': 'on' if data['on'] else 'off'}
        if what == 'probe' and method == 'POST' and len(rest) == 2:
            return 200, self.services.ensure_runtime(phone, force=True)
        if what == 'file' and len(rest) == 2:
            return self._phone_file(method, phone, query, length, stream)
        if what == 'apps':
            return self._apps(method, phone, rest[2:], query, length, stream)
        raise Refused(404, 'not_found')

    def _abilities(self, phone):
        data = self.services.load()
        known = data['devices'].get(phone) or {}
        mine = sorted(s['id'] for s in data['workloads'].values() if phone in s.get('placements', {}))
        kind = None if known.get('proot') is None else ('busybox' if not known['proot'] else ('alpine' if known.get('clock') else 'alpine-3.12'))
        return {'arch': known.get('arch'), 'linux_roots': known.get('proot'), 'linux_clock': known.get('clock'), 'linux': kind, 'toolbox': bool(known.get('toolbox')), 'services': mine}

    def devices(self, live=False):
        slots = self.phones.slots()
        out = []
        for name in sorted(slots):
            item = {'id': name, 'state': self.phones.state(name), 'never_wake': self.phones.never_wake(name)}
            item.update(self._abilities(name))
            out.append(item)
        if live:
            def read(item):
                if item['state'] != 'online':
                    return
                try:
                    item.update(self.phones.info(item['id']))
                except phone_exec.ExecError as exc:
                    item['error'] = exc.code
            with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
                list(pool.map(read, out))
        return out

    def _phone_file(self, method, phone, query, length, stream):
        path = query.get('path', '')
        if not re.fullmatch(r'/[^\x00-\x1f\\\'"`$;&|<>*?]{1,400}', path) or '/../' in path + '/':
            raise Refused(400, 'invalid_path')
        if method == 'GET':
            handle, temp = tempfile.mkstemp(prefix='cluster-pull-')
            os.close(handle)
            try:
                size = self.phones.sh(phone, 'wc -c < ' + _quote(path), 20)
                if size['exit'] or not size['output'].strip().isdigit():
                    raise Refused(404, 'no_such_file')
                if int(size['output'].strip()) > MAX_DOWNLOAD:
                    raise Refused(413, 'file_too_large', limit=MAX_DOWNLOAD)
                self.phones.pull(phone, path, temp)
                data = Path(temp).read_bytes()
            finally:
                if os.path.exists(temp):
                    os.unlink(temp)
            if len(data) > MAX_DOWNLOAD:
                raise Refused(413, 'file_too_large', limit=MAX_DOWNLOAD)
            return 200, Download(data, path.rsplit('/', 1)[1] or 'file')
        if method == 'PUT':
            if type(length) is not int or not 0 < length <= workloads.MAX_UPLOAD:
                raise Refused(400, 'invalid_file_size')
            handle, temp = tempfile.mkstemp(prefix='cluster-push-')
            try:
                left = length
                with os.fdopen(handle, 'wb') as out:
                    while left:
                        chunk = stream.read(min(left, 1 << 20))
                        if not chunk:
                            raise Refused(400, 'upload_incomplete')
                        out.write(chunk)
                        left -= len(chunk)
                self.phones.push(phone, temp, path)
            finally:
                if os.path.exists(temp):
                    os.unlink(temp)
            return 201, {'path': path, 'bytes': length}
        raise Refused(405, 'method_not_allowed')

    def _apps(self, method, phone, rest, query, length, stream):
        if not rest:
            if method == 'GET':
                return 200, {'packages': self.phones.packages(phone, query.get('all') == '1')}
            if method == 'POST':
                data = self._json(length, stream, ('file', 'path'))
                reference = data.get('file') or data.get('path')
                if not isinstance(reference, str) or len(data) != 1 or not (workloads.FILE_ID.fullmatch(reference) or re.fullmatch(r'apk[A-Za-z0-9._-]*/[A-Za-z0-9._-]+\.apk', reference)):
                    raise Refused(400, 'invalid_request', hint='{"file": "<upload id>"} or {"path": "apk.../Name.apk"}')
                return 200, {'installed': self.phones.install(phone, self.services.local_file(reference))}
            raise Refused(405, 'method_not_allowed')
        package = rest[0]
        if not phone_exec.PACKAGE.fullmatch(package):
            raise Refused(400, 'invalid_package')
        if len(rest) == 1 and method == 'DELETE':
            self._guard(package, query.get('force') == '1')
            self.phones.uninstall(phone, package)
            return 200, {'uninstalled': package}
        if len(rest) == 2 and method == 'POST' and rest[1] == 'start':
            data = self._json(length, stream, ('component', 'service'))
            self.phones.start_app(phone, package, data.get('component'), service=data.get('service') is True)
            return 200, {'started': package}
        if len(rest) == 2 and method == 'POST' and rest[1] == 'stop':
            data = self._json(length, stream, ('force',))
            self._guard(package, data.get('force') is True)
            self.phones.stop_app(phone, package)
            return 200, {'stopped': package}
        raise Refused(404, 'not_found')

    def _guard(self, package, force):
        if not force and self.protected(package):
            raise Refused(409, 'protected_package', hint='this app keeps the phone in the cluster; repeat with force to do it anyway')

    # ---- uploads, services, catalogue ---------------------------------------------------

    def _files(self, method, rest, length, stream):
        if not rest and method == 'GET':
            return 200, {'files': self.services.list_files()}
        if len(rest) == 1 and method == 'PUT':
            return 201, self.services.store_file(rest[0], stream, length)
        if len(rest) == 1 and method == 'DELETE':
            return 200, self.services.delete_file(rest[0])
        raise Refused(404 if len(rest) > 1 else 405, 'not_found' if len(rest) > 1 else 'method_not_allowed')

    def _services(self, method, rest, query, actor, length, stream):
        s = self.services
        if not rest:
            if method == 'GET':
                return 200, {'services': s.list(), 'reconcile': s.last_pass}
            if method == 'POST':
                return 201, s.create(self._json(length, stream, None), actor)
            raise Refused(405, 'method_not_allowed')
        ident = rest[0]
        if len(rest) == 1:
            if method == 'GET':
                return 200, s.get(ident)
            if method == 'DELETE':
                return 200, s.remove(ident, actor, force=query.get('force') == '1')
            raise Refused(405, 'method_not_allowed')
        action = rest[1]
        if len(rest) == 2 and method == 'GET' and action == 'logs':
            return 200, s.logs(ident, query.get('phone'), self._number(query, 'lines', 100))
        if len(rest) != 2 or method != 'POST':
            raise Refused(404, 'not_found')
        if action in ('start', 'stop'):
            self._json(length, stream, ())
            return 202, s.set_running(ident, action == 'start', actor)
        if action == 'restart':
            self._json(length, stream, ())
            return 202, s.restart(ident, actor)
        if action == 'update':
            self._json(length, stream, ())
            return 202, s.update(ident, actor)
        if action == 'scale':
            return 202, s.scale(ident, self._json(length, stream, ('replicas',), ('replicas',))['replicas'], actor)
        if action == 'move':
            data = self._json(length, stream, ('from', 'to'), ('from', 'to'))
            return 202, s.migrate(ident, data['from'], data['to'], actor)
        if action == 'autostart':
            return 200, s.set_autostart(ident, self._json(length, stream, ('on',), ('on',))['on'], actor)
        raise Refused(404, 'not_found')

    def _catalog(self, method, rest, actor, length, stream):
        s = self.services
        if not rest:
            if method == 'GET':
                return 200, {'catalog': s.catalog()}
            if method == 'POST':
                return 201, s.catalog_add(self._json(length, stream, None), actor)
            raise Refused(405, 'method_not_allowed')
        if len(rest) == 2 and method == 'POST' and rest[1] == 'install':
            data = self._json(length, stream, ('target', 'replicas'))
            target, replicas = data.get('target', 'auto'), data.get('replicas', 1)
            if not isinstance(target, str) or type(replicas) is not int or not 1 <= replicas <= 8:
                raise Refused(400, 'invalid_request')
            return 202, s.catalog_install(rest[0], actor, target, replicas)
        if len(rest) == 2 and method == 'POST' and rest[1] == 'remove':
            self._json(length, stream, ())
            return 202, s.catalog_remove(rest[0], actor)
        raise Refused(404, 'not_found')

    # ---- journal and the two programs ---------------------------------------------------

    def read_journal(self, limit):
        if not 1 <= limit <= 500:
            raise Refused(400, 'invalid_limit')
        if self.journal_path is None or not self.journal_path.exists():
            return []
        with open(self.journal_path, 'rb') as handle:
            handle.seek(0, 2)
            size = handle.tell()
            handle.seek(max(0, size - 400 * limit))
            lines = handle.read().decode('utf-8', 'replace').splitlines()
        out = []
        for line in lines[-limit:]:
            try:
                out.append(json.loads(line))
            except ValueError:
                continue
        return out

    def _restart(self, name):
        unit = UNITS.get(name)
        if unit is None:
            raise Refused(404, 'unknown_program', known=sorted(UNITS))
        try:
            result = self.runner(['systemctl', '--user', '--no-block', 'restart', unit], capture_output=True, timeout=15, check=False)
        except (OSError, subprocess.SubprocessError) as exc:
            raise Refused(502, 'restart_failed', reason=type(exc).__name__) from exc
        if result.returncode:
            raise Refused(502, 'restart_failed', reason=result.stderr.decode('utf-8', 'replace').strip()[:200])
        return 202, {'restarting': unit}


def _quote(value):
    return "'" + value.replace("'", "'\\''") + "'"


def protected_package(package):
    return package in PROTECTED_PACKAGES or package == 'android' or package.startswith('com.android.')


def build(root, registry, lock, here, busy=None, cluster_up=None):
    """The interface as both programs use it: same phones, same state, same journal."""
    state = registry.root

    def never_wake():
        return set(json.loads((state / 'never-wake.json').read_text(encoding='utf-8')))

    def actors():
        path = state / 'agent-actors.json'
        if not path.exists():
            return set(DEFAULT_ACTORS)
        names = json.loads(path.read_text(encoding='utf-8'))
        if not isinstance(names, list):
            raise ValueError('agent-actors.json must be a list of names')
        return {n for n in names if isinstance(n, str)}
    phones = phone_exec.Phones(registry, never_wake=never_wake)
    services = workloads.Workloads(root, phones, lock, busy=busy, catalog_path=Path(__file__).resolve().parent / 'workload-catalog.json')
    return Api(phones, services, registry.journal, actors=actors, protected=protected_package, here=here,
               journal_path=state / 'journal.jsonl', cluster_up=cluster_up)


def send(handler, status, body):
    """Write an answer of `Api.handle` through a BaseHTTPRequestHandler."""
    if isinstance(body, Download):
        data, kind = body.data, 'application/octet-stream'
        extra = {'Content-Disposition': 'attachment; filename="' + re.sub(r'[^A-Za-z0-9._-]', '_', body.name) + '"'}
    else:
        data, kind, extra = json.dumps(body, allow_nan=False, separators=(',', ':')).encode(), 'application/json; charset=utf-8', {}
    handler.send_response(status)
    handler.send_header('Content-Type', kind)
    handler.send_header('Cache-Control', 'no-store')
    handler.send_header('Content-Length', str(len(data)))
    for key, value in extra.items():
        handler.send_header(key, value)
    handler.end_headers()
    handler.wfile.write(data)
