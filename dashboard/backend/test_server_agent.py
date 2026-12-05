"""Tests for the agents' interface and the services as the dashboard server mounts them."""
import io
import json
import types
import unittest
import unittest.mock

import agent_api
from test_server import s
from test_server_ui import handler


class FakeServices:
    def __init__(self):
        self.calls = []
        self.fail = None
        self.view = {'containers': [{'id': 'web', 'name': 'web', 'image': 'nginx:alpine', 'hosts': ['A', 'B'], 'running': True},
                                    {'id': 'job', 'name': 'job', 'image': 'sh -c x', 'hosts': [], 'running': False}],
                     'programs': [{'id': 'tools', 'name': 'Werkzeuge', 'cmd': 'apk add curl', 'hosts': ['A', 'B', 'C'], 'progress': 100}],
                     'apps': [{'id': 'cache', 'state': 'available'}], 'tasks': [{'id': 'w-1', 'title': 'web einrichten', 'target': 'A', 'status': 'ok'}]}

    def page(self):
        if self.fail:
            raise self.fail
        return self.view

    def __getattr__(self, name):
        def call(*args):
            self.calls.append((name,) + args)
            if self.fail:
                raise self.fail
        return call


class FakeAgent:
    def __init__(self):
        self.services = FakeServices()
        self.notes = []
        self.handled = []

    def actor(self, headers):
        name = headers.get(agent_api.HEADER)
        return name if name in ('codex', 'jarvis') and not headers.get('Origin') else None

    def note(self, *args):
        self.notes.append(args)

    def handle(self, method, target, headers, length, stream):
        self.handled.append((method, target, length))
        return 201, {'ok': True}


def agent_handler(path, body=None, actor='codex', content_type='application/json'):
    h, sent = handler(path, body, origin=None, content_type=content_type)
    raw = json.dumps(body).encode() if body is not None else b''
    values = {'Host': 'host', 'Content-Length': str(len(raw))}
    if actor:
        values[agent_api.HEADER] = actor
    h.headers = types.SimpleNamespace(get=lambda key, default=None: values.get(key, default), get_content_type=lambda: content_type)
    return h, sent


class WhoMayChange(unittest.TestCase):
    def test_page_and_known_agent_pass_and_nobody_else(self):
        agent = FakeAgent()
        with unittest.mock.patch.object(s, 'AGENT', agent):
            page, _ = handler('/api/ui/action', {})
            self.assertTrue(page.from_page_or_agent())
            self.assertEqual(agent.notes, [])
            known, _ = agent_handler('/api/pool/start?x=1', {})
            self.assertTrue(known.from_page_or_agent())
            self.assertEqual(agent.notes, [('codex', None, 'POST /api/pool/start', 'accepted')])
            for h, _ in (agent_handler('/api/chat', {}, actor='stranger'), agent_handler('/api/chat', {}, actor=None), agent_handler('/api/chat', {}, content_type='text/plain'),
                         handler('/api/chat', {}, origin='http://evil.example')):
                self.assertFalse(h.from_page_or_agent())
        with unittest.mock.patch.object(s, 'AGENT', None):
            self.assertFalse(agent_handler('/api/chat', {})[0].from_page_or_agent())
            self.assertTrue(handler('/api/chat', {})[0].from_page_or_agent())

    def test_an_agent_can_use_a_page_route(self):
        agent = FakeAgent()
        with unittest.mock.patch.object(s, 'AGENT', agent), unittest.mock.patch.object(s, 'set_rule', return_value=None) as rule:
            h, sent = agent_handler('/api/ui/action', {'type': 'rule.toggle', 'payload': {'id': 'battery', 'on': False}}, actor='jarvis')
            h.ui_action()
        self.assertEqual(sent, [(200, [])])
        rule.assert_called_once_with('battery', False)
        h, sent = agent_handler('/api/ui/action', {'type': 'rule.toggle', 'payload': {'id': 'battery', 'on': False}}, actor='stranger')
        with unittest.mock.patch.object(s, 'AGENT', agent):
            h.ui_action()
        self.assertEqual(sent, [(403, {'error': 'forbidden'})])


class Mounted(unittest.TestCase):
    def raw_handler(self, method, path, body=b''):
        h = s.Handler.__new__(s.Handler)
        h.command, h.path = method, path
        values = {'Host': 'host', 'Content-Length': str(len(body)), agent_api.HEADER: 'codex'}
        h.headers = types.SimpleNamespace(get=lambda key, default=None: values.get(key, default), get_content_type=lambda: 'application/json')
        h.rfile = io.BytesIO(body)
        h.allowed = lambda: True
        h.connection = types.SimpleNamespace(settimeout=lambda seconds: None)
        sent = []
        h.reply = lambda status, data: sent.append((status, data))
        return h, sent

    def test_all_methods_reach_the_interface_under_its_prefix_only(self):
        agent = FakeAgent()
        with unittest.mock.patch.object(s, 'AGENT', agent), unittest.mock.patch.object(agent_api, 'send', lambda h, status, body: h.reply(status, body)):
            for method, path in (('GET', '/api/agent'), ('GET', '/api/agent/devices?live=1'), ('POST', '/api/agent/services'), ('PUT', '/api/agent/files/x'), ('DELETE', '/api/agent/services/web')):
                h, sent = self.raw_handler(method, path, b'{}' if method in ('POST', 'PUT') else b'')
                getattr(h, 'do_' + method)()
                self.assertEqual(sent, [(201, {'ok': True})], (method, path))
            self.assertEqual([m for m, t, n in agent.handled], ['GET', 'GET', 'POST', 'PUT', 'DELETE'])
            for method, path in (('PUT', '/api/chat'), ('DELETE', '/api/agentx'), ('PUT', '/api/agent')):
                h, sent = self.raw_handler(method, path)
                getattr(h, 'do_' + method)()
                self.assertEqual(sent, [(405, {'error': 'method_not_allowed'})], (method, path))
            h, sent = self.raw_handler('GET', '/api/agentx')
            h.do_GET()
            self.assertEqual(sent, [(404, {'error': 'not_found'})])

    def test_without_the_interface_the_answer_says_so_and_bad_length_is_refused(self):
        with unittest.mock.patch.object(s, 'AGENT', None):
            h, sent = self.raw_handler('GET', '/api/agent')
            h.do_GET()
            self.assertEqual(sent, [(503, {'error': 'agent_interface_unavailable'})])
        with unittest.mock.patch.object(s, 'AGENT', FakeAgent()):
            h, sent = self.raw_handler('POST', '/api/agent/services')
            h.headers = types.SimpleNamespace(get=lambda key, default=None: {'Host': 'host', 'Content-Length': 'many'}.get(key, default), get_content_type=lambda: 'application/json')
            h.do_POST()
            self.assertEqual(sent, [(400, {'error': 'invalid_request'})])


class PageSide(unittest.TestCase):
    def test_snapshot_carries_services_catalogue_and_their_tasks(self):
        agent = FakeAgent()
        with unittest.mock.patch.object(s, 'AGENT', agent):
            snap = s.ui_snapshot()
        self.assertEqual([c['id'] for c in snap['containers']], ['web', 'job'])
        self.assertEqual(snap['catalog'], [{'id': 'cache', 'state': 'available'}])
        self.assertIn('w-1', [t['id'] for t in snap['tasks']])
        self.assertIn({'id': 'tools', 'name': 'Werkzeuge', 'cmd': 'apk add curl', 'hosts': ['A', 'B', '+1'], 'progress': 100}, snap['programs'])
        self.assertEqual(snap['live']['unavailable'], ['discovery', 'heal'])
        with unittest.mock.patch.object(s, 'AGENT', None):
            snap = s.ui_snapshot()
        self.assertEqual((snap['containers'], snap['catalog']), ([], []))
        self.assertEqual(snap['live']['unavailable'], ['catalog', 'containers', 'discovery', 'heal'])

    def test_unreadable_service_state_gives_an_empty_view_not_a_broken_page(self):
        agent = FakeAgent()
        agent.services.fail = ValueError('broken')
        with unittest.mock.patch.object(s, 'AGENT', agent):
            self.assertEqual(s.service_view(), {'containers': [], 'programs': [], 'apps': [], 'tasks': []})
            self.assertEqual(s.ui_snapshot()['containers'], [])

    def test_page_clicks_reach_the_services(self):
        agent = FakeAgent()
        clicks = [('app.install', {'id': 'cache', 'target': 'A', 'replicas': 20}, ('catalog_install', 'cache', 'operator', 'A', 8)),
                  ('app.install', {'id': 'cache'}, ('catalog_install', 'cache', 'operator', 'auto', 1)),
                  ('app.remove', {'id': 'cache'}, ('catalog_remove', 'cache', 'operator')),
                  ('container.toggle', {'id': 'web', 'on': True}, ('set_running', 'web', True, 'operator')),
                  ('container.toggle', {'id': 'web', 'on': 'yes'}, ('set_running', 'web', False, 'operator')),
                  ('container.remove', {'id': 'web'}, ('remove', 'web', 'operator')),
                  ('container.restart', {'id': 'web'}, ('restart', 'web', 'operator')),
                  ('container.scale', {'id': 'web', 'replicas': 3}, ('scale', 'web', 3, 'operator')),
                  ('container.migrate', {'id': 'web', 'from': 'A', 'to': 'B'}, ('migrate', 'web', 'A', 'B', 'operator')),
                  ('container.update', {'id': 'web'}, ('update', 'web', 'operator')),
                  ('container.autostart', {'id': 'web', 'on': False}, ('set_autostart', 'web', False, 'operator'))]
        with unittest.mock.patch.object(s, 'AGENT', agent):
            for kind, payload, expected in clicks:
                h, sent = handler('/api/ui/action', {'type': kind, 'payload': payload})
                h.ui_action()
                self.assertEqual(sent, [(200, [])], kind)
                self.assertEqual(agent.services.calls[-1], expected, kind)

    def test_refused_click_becomes_a_sentence_for_the_operator(self):
        agent = FakeAgent()
        with unittest.mock.patch.object(s, 'AGENT', agent), unittest.mock.patch.object(s, 'ui_notice') as notice:
            agent.services.fail = agent_api.workloads.WorkloadError('phones_are_fixed')
            h, sent = handler('/api/ui/action', {'type': 'container.scale', 'payload': {'id': 'web', 'replicas': 2}})
            h.ui_action()
            self.assertIn('feste Handys', sent[0][1][0]['text'])
            notice.assert_called_once()
            agent.services.fail = agent_api.workloads.WorkloadError('some_new_word')
            self.assertEqual(s.service_action('container.restart', {'id': 'web'}), 'Nicht ausgeführt: some_new_word')
            agent.services.fail = OSError('disk')
            self.assertEqual(s.service_action('container.restart', {'id': 'web'}), 'Der Zustand der Dienste ließ sich nicht schreiben.')
            agent.services.fail = None
            self.assertEqual(s.service_action('container.restart', {'id': 5}), 'Ungültige Angabe.')
            self.assertEqual(s.service_action('app.install', {'id': 'x', 'replicas': 'two'}), 'Ungültige Angabe.')
        with unittest.mock.patch.object(s, 'AGENT', None):
            self.assertEqual(s.service_action('container.restart', {'id': 'web'}), 'Die Dienste-Verwaltung läuft nicht.')

    def test_console_lists_the_services(self):
        with unittest.mock.patch.object(s, 'AGENT', FakeAgent()):
            out = s.run_console('docker ps', [])
        lines = out[0]['text'].split('\n')
        self.assertEqual(len(lines), 2)
        self.assertTrue(lines[0].startswith('web') and 'nginx:alpine' in lines[0] and 'läuft' in lines[0] and lines[0].endswith('A B'))
        self.assertTrue('steht' in lines[1] and lines[1].endswith('–'))
        self.assertTrue(out[-1]['done'])

    def test_phones_that_carry_a_model(self):
        control = types.SimpleNamespace(data={'state': 'active', 'plan': {'assignments': [{'device_id': 'A'}, {'device_id': 'B'}, 'junk', {'role': 'x'}]}})
        pool = types.SimpleNamespace(data={'state': 'active', 'members': {'C': {}}})
        with unittest.mock.patch.object(s, 'CONTROL', control), unittest.mock.patch.object(s, 'POOL', pool):
            self.assertEqual(s.model_phones(), {'A', 'B', 'C'})
        idle = types.SimpleNamespace(data={'state': 'stopped', 'plan': {'assignments': [{'device_id': 'A'}]}, 'members': {'C': {}}})
        with unittest.mock.patch.object(s, 'CONTROL', idle), unittest.mock.patch.object(s, 'POOL', idle):
            self.assertEqual(s.model_phones(), set())
        with unittest.mock.patch.object(s, 'CONTROL', None), unittest.mock.patch.object(s, 'POOL', None):
            self.assertEqual(s.model_phones(), set())


if __name__ == '__main__':
    unittest.main()
