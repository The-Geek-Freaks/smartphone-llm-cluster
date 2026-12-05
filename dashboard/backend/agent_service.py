"""The standby program: the agents' interface without the dashboard.

It listens on its own port (47833). Everything under /api/agent it answers itself; every
other /api request it passes on to the dashboard (47832), so an agent needs one address
only. While the dashboard is down, the phones and the services on them stay controllable
here, the services keep being looked after, and `POST /api/agent/control/dashboard/restart`
brings the dashboard back.

Run on the fleet host with Python 3.11+. Both programs work on the same state files; file
locks keep them apart.
"""
import http.client
import ipaddress
import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import agent_api

ROOT = Path(os.environ.get('PHONE_CLUSTER_ROOT', Path.home() / '.local/share/phone-cluster'))
PORT = int(os.environ.get('AGENT_API_PORT', '47833'))
ADDRESSES = os.environ.get('AGENT_API_BIND', '100.64.0.10,192.168.1.10').split(',')
PEERS = [ipaddress.ip_network(x) for x in os.environ.get('AGENT_API_PEERS', '192.168.1.0/24,100.64.0.0/10').split(',')]
DASHBOARD = os.environ.get('AGENT_API_DASHBOARD', '192.168.1.10:47832')
MAX_FORWARD = 65536
MAX_ANSWER = 8 * 1024 * 1024
HEALTH = {'at': 0.0, 'up': None}
HEALTH_LOCK = threading.Lock()
MODELS = {'at': None, 'phones': set()}
API = None


def dashboard_up(connect=http.client.HTTPConnection, clock=time.monotonic):
    """Does the dashboard answer? Asked at most every five seconds."""
    with HEALTH_LOCK:
        if clock() - HEALTH['at'] < 5 and HEALTH['up'] is not None:
            return HEALTH['up']
    up = False
    try:
        link = connect(DASHBOARD.rsplit(':', 1)[0], int(DASHBOARD.rsplit(':', 1)[1]), timeout=2)
        try:
            link.request('GET', '/api/health', headers={'Host': DASHBOARD})
            up = link.getresponse().status == 200
        finally:
            link.close()
    except (OSError, http.client.HTTPException, ValueError):
        up = False
    with HEALTH_LOCK:
        HEALTH.update(at=clock(), up=up)
    return up


def model_phones(connect=http.client.HTTPConnection, clock=time.monotonic):
    """Phones that carry a model right now, asked from the dashboard; a new service prefers the others.

    The answer is a hint only. When the dashboard is down, the last answer is kept for
    five minutes and then forgotten.
    """
    now = clock()
    with HEALTH_LOCK:
        if MODELS['at'] is not None and now - MODELS['at'] < 30:
            return set(MODELS['phones'])
    names = set()
    try:
        for path in ('/api/cluster/state', '/api/pool/state'):
            link = connect(DASHBOARD.rsplit(':', 1)[0], int(DASHBOARD.rsplit(':', 1)[1]), timeout=4)
            try:
                link.request('GET', path, headers={'Host': DASHBOARD})
                answer = link.getresponse()
                data = json.loads(answer.read(MAX_ANSWER)) if answer.status == 200 else {}
            finally:
                link.close()
            if path.endswith('cluster/state') and data.get('state') in ('starting', 'active'):
                names.update(a['device_id'] for a in (data.get('plan') or {}).get('assignments') or [] if isinstance(a, dict) and isinstance(a.get('device_id'), str))
            pool = data.get('pool') if isinstance(data.get('pool'), dict) else {}
            if pool.get('state') not in (None, 'stopped'):
                names.update(m['id'] for m in pool.get('members') or [] if isinstance(m, dict) and isinstance(m.get('id'), str))
    except (OSError, http.client.HTTPException, ValueError, AttributeError):
        with HEALTH_LOCK:
            if MODELS['at'] is not None and now - MODELS['at'] < 300:
                return set(MODELS['phones'])
            MODELS.update(at=None, phones=set())
        return set()
    with HEALTH_LOCK:
        MODELS.update(at=now, phones=names)
    return set(names)


def forward(method, target, headers, body, connect=http.client.HTTPConnection):
    """Pass a request for the dashboard on and return (status, content type, bytes)."""
    passed = {'Host': DASHBOARD, 'Accept': 'application/json'}
    for name in ('Content-Type', agent_api.HEADER):
        if headers.get(name):
            passed[name] = headers[name]
    try:
        link = connect(DASHBOARD.rsplit(':', 1)[0], int(DASHBOARD.rsplit(':', 1)[1]), timeout=150)
        try:
            link.request(method, target, body=body or None, headers=passed)
            answer = link.getresponse()
            data = answer.read(MAX_ANSWER + 1)
            if len(data) > MAX_ANSWER:
                return 502, 'application/json; charset=utf-8', json.dumps({'error': 'answer_too_large'}).encode()
            return answer.status, answer.getheader('Content-Type', 'application/json; charset=utf-8'), data
        finally:
            link.close()
    except (OSError, http.client.HTTPException, ValueError):
        hint = 'the dashboard does not answer; POST /api/agent/control/dashboard/restart starts it again'
        return 503, 'application/json; charset=utf-8', json.dumps({'error': 'dashboard_down', 'hint': hint}).encode()


class BoundedServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, *args):
        super().__init__(*args)
        self.slots = threading.BoundedSemaphore(32)

    def process_request(self, request, address):
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self, request, address):
        try:
            super().process_request_thread(request, address)
        finally:
            self.slots.release()


class Handler(BaseHTTPRequestHandler):
    server_version = 'PhoneAgentApi'
    sys_version = ''
    hosts = set()

    def setup(self):
        super().setup()
        self.connection.settimeout(30)

    def log_message(self, *args):
        pass

    def allowed(self):
        try:
            return self.headers.get('Host', '') in self.hosts and any(ipaddress.ip_address(self.client_address[0]) in n for n in PEERS)
        except ValueError:
            return False

    def answer(self, method):
        if not self.allowed():
            return agent_api.send(self, 403, {'error': 'forbidden'})
        try:
            length = int(self.headers.get('Content-Length', '0'))
        except ValueError:
            return agent_api.send(self, 400, {'error': 'invalid_request'})
        path = self.path.split('?', 1)[0]
        if path == agent_api.PREFIX or path.startswith(agent_api.PREFIX + '/'):
            status, body = API.handle(method, self.path, self.headers, length, self.rfile)
            return agent_api.send(self, status, body)
        if not path.startswith('/api/') or method not in ('GET', 'POST'):
            return agent_api.send(self, 404, {'error': 'not_found'})
        if method == 'POST' and API.actor(self.headers) is None:
            return agent_api.send(self, 401, {'error': 'actor_required', 'hint': 'send the header ' + agent_api.HEADER + ' with your name'})
        if not 0 <= length <= MAX_FORWARD:
            return agent_api.send(self, 400, {'error': 'invalid_request'})
        status, kind, data = forward(method, self.path, self.headers, self.rfile.read(length) if length else b'')
        self.send_response(status)
        self.send_header('Content-Type', kind)
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self.answer('GET')

    def do_POST(self):
        self.answer('POST')

    def do_PUT(self):
        self.answer('PUT')

    def do_DELETE(self):
        self.answer('DELETE')


def main():
    global API
    sys.path.insert(0, str(ROOT / 'fleet'))
    from registry import Registry, lock
    if any(not (ipaddress.ip_address(a).is_private or ipaddress.ip_address(a) in ipaddress.ip_network('100.64.0.0/10')) for a in ADDRESSES):
        raise SystemExit('private bind addresses required')
    API = agent_api.build(ROOT, Registry(ROOT / 'state/registry.json'), lock, 'agent-api', busy=model_phones, cluster_up=dashboard_up)
    Handler.hosts = {a + ':' + str(PORT) for a in ADDRESSES}
    servers = [BoundedServer((address, PORT), Handler) for address in ADDRESSES]
    threading.Thread(target=API.services.loop, daemon=True).start()
    for server in servers[1:]:
        threading.Thread(target=server.serve_forever, daemon=True).start()
    servers[0].serve_forever()


if __name__ == '__main__':
    main()
