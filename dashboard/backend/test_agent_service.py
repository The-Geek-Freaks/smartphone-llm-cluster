import http.client
import ipaddress
import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer

import agent_api
import agent_service as svc


class FakeDashboard(BaseHTTPRequestHandler):
    seen = []
    answers = {}

    def log_message(self, *args):
        pass

    def _answer(self):
        length = int(self.headers.get('Content-Length', '0'))
        body = self.rfile.read(length) if length else b''
        FakeDashboard.seen.append((self.command, self.path, self.headers.get('Host'), self.headers.get(agent_api.HEADER), self.headers.get('Accept'), body))
        data = json.dumps(FakeDashboard.answers.get(self.path, {'status': 'ok', 'path': self.path})).encode()
        self.send_response(200 if self.path != '/api/missing' else 404)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    do_GET = do_POST = _answer


class FakeApi:
    def __init__(self):
        self.calls = []

    def actor(self, headers):
        return headers.get(agent_api.HEADER) if headers.get(agent_api.HEADER) in ('codex', 'jarvis') else None

    def handle(self, method, target, headers, length, stream):
        body = stream.read(length) if length else b''
        self.calls.append((method, target, body))
        if target.endswith('/download'):
            return 200, agent_api.Download(b'\x00\x01binary', 'a b.bin')
        return 200, {'method': method, 'target': target, 'bytes': len(body)}


class Standby(unittest.TestCase):
    def setUp(self):
        FakeDashboard.seen = []
        FakeDashboard.answers = {}
        svc.MODELS.update(at=None, phones=set())
        self.dashboard = HTTPServer(('127.0.0.1', 0), FakeDashboard)
        threading.Thread(target=self.dashboard.serve_forever, daemon=True).start()
        self.keep = (svc.DASHBOARD, svc.PEERS, svc.API, svc.Handler.hosts, dict(svc.HEALTH))
        svc.DASHBOARD = '127.0.0.1:%d' % self.dashboard.server_address[1]
        svc.PEERS = [ipaddress.ip_network('127.0.0.0/8')]
        svc.API = FakeApi()
        svc.HEALTH.update(at=0.0, up=None)
        self.server = svc.BoundedServer(('127.0.0.1', 0), svc.Handler)
        self.port = self.server.server_address[1]
        svc.Handler.hosts = {'127.0.0.1:%d' % self.port}
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.dashboard.shutdown()
        self.dashboard.server_close()
        svc.DASHBOARD, svc.PEERS, svc.API, svc.Handler.hosts, health = self.keep
        svc.HEALTH.update(health)

    def ask(self, method, path, body=None, actor='codex', host=None):
        link = http.client.HTTPConnection('127.0.0.1', self.port, timeout=10)
        headers = {'Host': host or '127.0.0.1:%d' % self.port}
        if actor:
            headers[agent_api.HEADER] = actor
        if body is not None:
            headers['Content-Type'] = 'application/json'
        link.request(method, path, body=body, headers=headers)
        answer = link.getresponse()
        data = answer.read()
        link.close()
        return answer.status, answer.getheader('Content-Type'), data, answer

    def test_agent_paths_are_answered_here_for_all_four_methods(self):
        for method in ('GET', 'POST', 'PUT', 'DELETE'):
            status, kind, data, _ = self.ask(method, '/api/agent/services?x=1', body=b'{}' if method in ('POST', 'PUT') else None)
            self.assertEqual((status, kind), (200, 'application/json; charset=utf-8'), method)
            self.assertEqual(json.loads(data)['method'], method)
        self.assertEqual(self.ask('GET', '/api/agent')[0], 200)
        self.assertEqual(FakeDashboard.seen, [])
        self.assertEqual(svc.API.calls[1], ('POST', '/api/agent/services?x=1', b'{}'))

    def test_download_is_sent_as_a_file(self):
        status, kind, data, answer = self.ask('GET', '/api/agent/devices/A/download')
        self.assertEqual((status, kind, data), (200, 'application/octet-stream', b'\x00\x01binary'))
        self.assertEqual(answer.getheader('Content-Disposition'), 'attachment; filename="a_b.bin"')

    def test_other_api_paths_go_to_the_dashboard_with_the_callers_name(self):
        status, kind, data, _ = self.ask('GET', '/api/ui/snapshot')
        self.assertEqual((status, json.loads(data)['path']), (200, '/api/ui/snapshot'))
        status, _, data, _ = self.ask('POST', '/api/chat', body=b'{"messages":[]}', actor='jarvis')
        self.assertEqual(status, 200)
        method, path, host, actor, accept, body = FakeDashboard.seen[-1]
        self.assertEqual((method, path, host, actor, accept, body), ('POST', '/api/chat', svc.DASHBOARD, 'jarvis', 'application/json', b'{"messages":[]}'))
        self.assertEqual(self.ask('GET', '/api/missing')[0], 404)

    def test_forwarded_changes_need_a_known_caller_and_only_get_and_post_are_passed_on(self):
        self.assertEqual(self.ask('POST', '/api/chat', body=b'{}', actor=None)[0], 401)
        self.assertEqual(self.ask('POST', '/api/chat', body=b'{}', actor='stranger')[0], 401)
        self.assertEqual(self.ask('DELETE', '/api/chat')[0], 404)
        self.assertEqual(self.ask('GET', '/index.html')[0], 404)
        self.assertEqual(self.ask('POST', '/api/chat', body=b'x' * (svc.MAX_FORWARD + 1))[0], 400)
        self.assertEqual(len(FakeDashboard.seen), 0)

    def test_wrong_host_header_is_refused(self):
        self.assertEqual(self.ask('GET', '/api/agent', host='evil.example')[0], 403)

    def test_dashboard_down_is_said_with_the_way_out(self):
        self.dashboard.shutdown()
        self.dashboard.server_close()
        status, _, data, _ = self.ask('GET', '/api/ui/snapshot')
        self.assertEqual((status, json.loads(data)['error']), (503, 'dashboard_down'))
        self.assertIn('/api/agent/control/dashboard/restart', json.loads(data)['hint'])
        self.assertEqual(self.ask('GET', '/api/agent/services')[0], 200)       # its own part keeps working
        self.dashboard = HTTPServer(('127.0.0.1', 0), FakeDashboard)          # so tearDown has a running server to close
        threading.Thread(target=self.dashboard.serve_forever, daemon=True).start()

    def test_phones_that_carry_a_model_are_asked_from_the_dashboard_and_remembered_for_a_while(self):
        FakeDashboard.answers = {'/api/cluster/state': {'state': 'active', 'plan': {'assignments': [{'device_id': 'A'}, {'device_id': 'B'}, 'junk']}},
                                 '/api/pool/state': {'pool': {'state': 'active', 'members': [{'id': 'C', 'state': 'ready'}]}, 'lb': {}}}
        ticks = [100.0]
        self.assertEqual(svc.model_phones(clock=lambda: ticks[0]), {'A', 'B', 'C'})
        asked = len(FakeDashboard.seen)
        self.assertEqual(svc.model_phones(clock=lambda: ticks[0]), {'A', 'B', 'C'})
        self.assertEqual(len(FakeDashboard.seen), asked)

        def refuse(*args, **kwargs):
            raise OSError('down')
        ticks[0] += 60
        self.assertEqual(svc.model_phones(connect=refuse, clock=lambda: ticks[0]), {'A', 'B', 'C'})     # dashboard just went down
        ticks[0] += 300
        self.assertEqual(svc.model_phones(connect=refuse, clock=lambda: ticks[0]), set())               # too old to trust
        FakeDashboard.answers = {'/api/cluster/state': {'state': 'stopped', 'plan': {'assignments': [{'device_id': 'A'}]}}, '/api/pool/state': {'pool': {'state': 'stopped', 'members': [{'id': 'C'}]}}}
        self.assertEqual(svc.model_phones(clock=lambda: ticks[0]), set())

    def test_health_of_the_dashboard_is_cached_briefly(self):
        ticks = [100.0]
        self.assertTrue(svc.dashboard_up(clock=lambda: ticks[0]))
        asked = len(FakeDashboard.seen)
        self.assertTrue(svc.dashboard_up(clock=lambda: ticks[0]))
        self.assertEqual(len(FakeDashboard.seen), asked)
        ticks[0] += 6
        svc.dashboard_up(clock=lambda: ticks[0])
        self.assertEqual(len(FakeDashboard.seen), asked + 1)

        def refuse(*args, **kwargs):
            raise OSError('down')
        ticks[0] += 6
        self.assertFalse(svc.dashboard_up(connect=refuse, clock=lambda: ticks[0]))


if __name__ == '__main__':
    unittest.main()
