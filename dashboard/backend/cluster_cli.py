#!/usr/bin/env python3
"""phone-cluster: the agents' interface to the phone cluster from a command line.

One file, standard library only, Python 3.8 or newer; copy it to any machine that can reach
the controller. It tries the addresses in order and takes the first that answers, so it
keeps working when one of the two programs on the controller, or one network path, is down:

    http://192.168.1.10:47832   dashboard, home network
    http://100.64.0.10:47833     agent interface, tailnet
    http://192.168.1.10:47833   agent interface, home network
    http://100.64.0.10:47832     dashboard, tailnet

Both programs answer every path: the dashboard serves /api/agent itself, the agent interface
passes the dashboard's own paths on. An address that does not accept a connection within
three seconds is skipped.

Your name comes from --actor, PHONE_CLUSTER_ACTOR or the file ~/.config/phone-cluster/actor.
Other addresses come from PHONE_CLUSTER_URLS (comma separated) or the file
~/.config/phone-cluster/urls (one per line); a machine outside the home network lists the
two tailnet addresses there.

On the controller itself `--direct` needs no program at all: it works on the phones and the
state files in this process. That is the way in when both programs are down.

Examples
    phone-cluster status
    phone-cluster phones --live
    phone-cluster shell LGV30 'getprop ro.product.model'
    phone-cluster linux Phone09 'apk add jq && jq --version'
    phone-cluster catalog-install whoami --replicas 2
    phone-cluster create service.json
    phone-cluster logs whoami
    phone-cluster chat 'Wie viele Beine hat eine Spinne?'
    phone-cluster api GET /api/ui/snapshot
"""
import argparse
import io
import json
import os
import socket
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

DEFAULT_URLS = ('http://192.168.1.10:47832', 'http://100.64.0.10:47833', 'http://192.168.1.10:47833', 'http://100.64.0.10:47832')
CONNECT_SECONDS = 3
HEADER = 'X-Cluster-Actor'
NO_PROXY = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class Unreachable(Exception):
    pass


def urls():
    given = os.environ.get('PHONE_CLUSTER_URLS', '')
    if not given.strip():
        try:
            given = (Path.home() / '.config/phone-cluster/urls').read_text(encoding='utf-8').replace('\n', ',')
        except OSError:
            given = ''
    return [u.strip().rstrip('/') for u in given.split(',') if u.strip() and not u.strip().startswith('#')] or list(DEFAULT_URLS)


def actor_name(given=None):
    name = given or os.environ.get('PHONE_CLUSTER_ACTOR')
    if not name:
        try:
            name = (Path.home() / '.config/phone-cluster/actor').read_text(encoding='utf-8').strip()
        except OSError:
            name = ''
    return name


def reachable(base, connect=socket.create_connection):
    """Does the address accept a connection soon? A filtered port must not cost the full waiting time."""
    parts = urllib.parse.urlsplit(base)
    try:
        connect((parts.hostname, parts.port or 80), CONNECT_SECONDS).close()
        return True
    except OSError:
        return False


def http_call(method, path, body, actor, timeout=120, opener=None, addresses=None, content_type='application/json', probe=reachable):
    """Send one request to the first address that answers. Returns (status, bytes, address)."""
    opener = opener or NO_PROXY.open
    tried = []
    for base in addresses or urls():
        if not probe(base):
            tried.append(base + ': no connection within %d s' % CONNECT_SECONDS)
            continue
        headers = {HEADER: actor, 'Accept': 'application/json'}
        if body is not None:
            headers['Content-Type'] = content_type
        request = urllib.request.Request(base + path, data=body, method=method, headers=headers)
        try:
            with opener(request, timeout=timeout) as answer:
                return answer.status, answer.read(), base
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read(), base
        except (urllib.error.URLError, OSError) as exc:
            tried.append(base + ': ' + str(getattr(exc, 'reason', exc))[:80])
    raise Unreachable('; '.join(tried))


def direct_call(method, path, body, actor):
    """The same request answered in this process, on the controller, without any server."""
    root = Path(os.environ.get('PHONE_CLUSTER_ROOT', Path.home() / '.local/share/phone-cluster'))
    for folder in (root / 'fleet', root / 'dashboard' / 'backend'):
        if str(folder) not in sys.path:
            sys.path.insert(0, str(folder))
    import agent_api
    from registry import Registry, lock
    api = agent_api.build(root, Registry(root / 'state/registry.json'), lock, 'direct')
    plain = path.split('?', 1)[0]
    if plain == '/api/agent/reconcile':
        return 200, json.dumps({'passes': [api.services.reconcile() for _ in range(2)]}).encode(), 'direct'
    if not (plain == agent_api.PREFIX or plain.startswith(agent_api.PREFIX + '/')):
        return 503, json.dumps({'error': 'needs_the_dashboard', 'hint': 'models, chat and page actions live in the dashboard program'}).encode(), 'direct'
    data = body or b''
    status, answer = api.handle(method, path, {HEADER: actor}, len(data), io.BytesIO(data))
    if isinstance(answer, agent_api.Download):
        return status, answer.data, 'direct'
    if method != 'GET' and plain.startswith((agent_api.PREFIX + '/services', agent_api.PREFIX + '/catalog')) and status < 300:
        # Nobody else may be looking after the services right now: do the work here.
        answer = dict(answer, reconcile=[api.services.reconcile() for _ in range(3)]) if isinstance(answer, dict) else answer
    return status, json.dumps(answer).encode(), 'direct'


def build_request(args):
    """Command line to (method, path, body bytes or None, content type). Local files are read here."""
    quote = lambda value: urllib.parse.quote(value, safe='')
    js = lambda value: json.dumps(value).encode()
    c, a = args.command, args.args

    def need(count, usage):
        if len(a) < count:
            raise SystemExit('usage: phone-cluster ' + c + ' ' + usage)
    agent = '/api/agent'
    if c == 'status':
        return 'GET', agent, None, None
    if c == 'phones':
        return 'GET', agent + '/devices' + ('?live=1' if args.live else ''), None, None
    if c == 'phone':
        need(1, 'PHONE')
        return 'GET', agent + '/devices/' + quote(a[0]), None, None
    if c in ('shell', 'linux'):
        need(2, 'PHONE COMMAND')
        return 'POST', agent + '/devices/' + quote(a[0]) + '/' + c, js({'cmd': ' '.join(a[1:]), 'timeout': min(args.timeout, 300 if c == 'shell' else 900)}), None
    if c == 'apps':
        need(1, 'PHONE')
        return 'GET', agent + '/devices/' + quote(a[0]) + '/apps', None, None
    if c == 'install':
        need(2, 'PHONE UPLOAD-ID|apk.../Name.apk')
        return 'POST', agent + '/devices/' + quote(a[0]) + '/apps', js({'path' if a[1].startswith('apk') else 'file': a[1]}), None
    if c == 'push':
        need(3, 'PHONE LOCAL-FILE /path/on/phone')
        return 'PUT', agent + '/devices/' + quote(a[0]) + '/file?path=' + quote(a[2]), Path(a[1]).read_bytes(), 'application/octet-stream'
    if c == 'pull':
        need(3, 'PHONE /path/on/phone LOCAL-FILE')
        return 'GET', agent + '/devices/' + quote(a[0]) + '/file?path=' + quote(a[1]), None, None
    if c == 'upload':
        need(1, 'LOCAL-FILE')
        return 'PUT', agent + '/files/' + quote(Path(a[0]).name), Path(a[0]).read_bytes(), 'application/octet-stream'
    if c == 'services':
        return 'GET', agent + '/services', None, None
    if c == 'service':
        need(1, 'ID')
        return 'GET', agent + '/services/' + quote(a[0]), None, None
    if c == 'create':
        need(1, 'FILE.json (or - for standard input)')
        text = sys.stdin.read() if a[0] == '-' else Path(a[0]).read_text(encoding='utf-8')
        return 'POST', agent + '/services', js(json.loads(text)), None
    if c in ('start', 'stop', 'restart', 'update'):
        need(1, 'ID')
        return 'POST', agent + '/services/' + quote(a[0]) + '/' + c, b'{}', None
    if c == 'scale':
        need(2, 'ID COPIES')
        return 'POST', agent + '/services/' + quote(a[0]) + '/scale', js({'replicas': int(a[1])}), None
    if c == 'move':
        need(3, 'ID FROM-PHONE TO-PHONE')
        return 'POST', agent + '/services/' + quote(a[0]) + '/move', js({'from': a[1], 'to': a[2]}), None
    if c == 'remove':
        need(1, 'ID')
        return 'DELETE', agent + '/services/' + quote(a[0]) + ('?force=1' if args.force else ''), None, None
    if c == 'logs':
        need(1, 'ID [PHONE]')
        query = {'lines': args.lines}
        if len(a) > 1:
            query['phone'] = a[1]
        return 'GET', agent + '/services/' + quote(a[0]) + '/logs?' + urllib.parse.urlencode(query), None, None
    if c == 'catalog':
        return 'GET', agent + '/catalog', None, None
    if c == 'catalog-install':
        need(1, 'ID')
        return 'POST', agent + '/catalog/' + quote(a[0]) + '/install', js({'target': args.target, 'replicas': args.replicas}), None
    if c == 'catalog-remove':
        need(1, 'ID')
        return 'POST', agent + '/catalog/' + quote(a[0]) + '/remove', b'{}', None
    if c == 'tasks':
        return 'GET', agent + '/tasks', None, None
    if c == 'journal':
        return 'GET', agent + '/journal?limit=' + str(args.limit), None, None
    if c == 'reconcile':
        return 'POST', agent + '/reconcile', b'{}', None
    if c == 'models':
        return 'GET', '/api/ui/snapshot', None, None
    if c == 'chat':
        need(1, 'TEXT')
        return 'POST', '/api/chat', js({'device_id': args.phone or '', 'messages': [{'role': 'user', 'content': ' '.join(a)}], 'max_tokens': args.max_tokens}), None
    if c == 'action':
        need(1, 'TYPE [JSON]')
        return 'POST', '/api/ui/action', js({'type': a[0], 'payload': json.loads(a[1]) if len(a) > 1 else {}}), None
    if c == 'api':
        need(2, 'METHOD /path [JSON | @file]')
        body = None
        if len(a) > 2:
            body = Path(a[2][1:]).read_bytes() if a[2].startswith('@') else a[2].encode()
        return a[0].upper(), a[1], body, None
    raise SystemExit('unknown command: ' + c + ' (see --help)')


def parse(argv=None):
    """Options may stand before or after the command; a command line for a phone is taken as it is."""
    def options(parser):
        parser.add_argument('--actor', help='your name in the journal (one of the names the interface knows, see GET /api/agent)')
        parser.add_argument('--direct', action='store_true', default=None, help='on the controller: work without any server')
        parser.add_argument('--timeout', type=int, help='seconds to wait for an answer (default 120)')
    top = argparse.ArgumentParser(prog='phone-cluster', description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    options(top)
    top.add_argument('command')
    top.add_argument('rest', nargs=argparse.REMAINDER)
    args = top.parse_args(argv)
    tail = argparse.ArgumentParser(prog='phone-cluster ' + args.command, add_help=False)
    options(tail)
    tail.add_argument('--live', action='store_true', help='phones: read memory, battery and storage now')
    tail.add_argument('--force', action='store_true', help='remove: forget copies on phones that are away')
    tail.add_argument('--lines', type=int, default=100)
    tail.add_argument('--limit', type=int, default=100)
    tail.add_argument('--target', default='auto', help='catalog-install: a phone, or auto')
    tail.add_argument('--replicas', type=int, default=1)
    tail.add_argument('--phone', help='chat: the phone that leads the model')
    tail.add_argument('--model', help='chat: part of the name of the loaded model to ask')
    tail.add_argument('--max-tokens', type=int, default=128)
    tail.add_argument('args', nargs='*')
    if args.command in ('shell', 'linux'):
        # Everything after the phone's name belongs to the phone, dashes included.
        more = tail.parse_args([])
        more.args = list(args.rest)
    else:
        more = tail.parse_intermixed_args(args.rest)
    for key in ('actor', 'direct', 'timeout'):
        if getattr(more, key) is None:
            setattr(more, key, getattr(args, key))
    more.command = args.command
    more.direct = bool(more.direct)
    more.timeout = more.timeout or 120
    return more


def lead_phone(snapshot, wanted=None):
    """The phone to ask for a loaded model: the first of its phones. `wanted` is part of the model's name."""
    for model in snapshot.get('models') or []:
        hosts = model.get('hosts') or []
        if hosts and (not wanted or wanted.lower() in (str(model.get('id')) + ' ' + str(model.get('name'))).lower()):
            return hosts[0]
    return None


def models_view(snapshot):
    return {'loaded': [{k: m.get(k) for k in ('id', 'name', 'kind', 'state', 'hosts', 'tokPerSec', 'ramGb')} for m in snapshot.get('models') or []],
            'library': [{k: b.get(k) for k in ('id', 'name', 'meta', 'state', 'fit')} for b in (snapshot.get('llm') or {}).get('library') or []]}


def main(argv=None, call=None, out=sys.stdout, err=sys.stderr):
    for stream in (out, err):
        # Answers carry names and arrows outside ASCII; a Windows console or pipe would refuse them otherwise.
        if hasattr(stream, 'reconfigure'):
            stream.reconfigure(encoding='utf-8', errors='replace')
    args = parse(argv)
    actor = actor_name(args.actor)
    if not actor:
        err.write('no name: use --actor, PHONE_CLUSTER_ACTOR or ~/.config/phone-cluster/actor\n')
        return 3
    call = call or ((lambda m, p, b, t, kind: direct_call(m, p, b, actor)) if args.direct else
                    (lambda m, p, b, t, kind: http_call(m, p, b, actor, timeout=t, content_type=kind or 'application/json')))
    method, path, body, kind = build_request(args)
    try:
        if args.command == 'chat' and not args.phone:
            status, raw, _ = call('GET', '/api/ui/snapshot', None, 30, None)
            lead = lead_phone(json.loads(raw), args.model) if status == 200 else None
            if not lead:
                err.write('no such model is loaded (or the dashboard is down); see: phone-cluster models\n')
                return 1
            body = json.dumps(dict(json.loads(body), device_id=lead)).encode()
        status, raw, where = call(method, path, body, args.timeout + 30, kind)
    except Unreachable as exc:
        err.write('no address answered: ' + str(exc) + '\n')
        return 2
    if args.command == 'pull' and status == 200:
        Path(args.args[2]).write_bytes(raw)
        out.write(json.dumps({'saved': args.args[2], 'bytes': len(raw)}) + '\n')
        return 0
    try:
        data = json.loads(raw)
    except ValueError:
        out.write(raw.decode('utf-8', 'replace'))
        return 0 if status < 300 else 1
    if status < 300 and args.command in ('shell', 'linux') and isinstance(data, dict) and 'output' in data:
        out.write(data['output'])
        return int(data.get('exit') or 0)
    if status < 300 and args.command == 'models':
        data = models_view(data)
    if status < 300 and args.command == 'chat' and isinstance(data, dict) and 'content' in data:
        out.write(data['content'].rstrip('\n') + '\n')
        return 0
    if args.command == 'status' and isinstance(data, dict):
        data = {'answered_by': where, 'you': data.get('you'), 'served_by': data.get('served_by'), 'dashboard_up': data.get('dashboard_up'),
                'phones': data.get('phones'), 'reconcile': data.get('reconcile')}
    out.write(json.dumps(data, indent=1, ensure_ascii=False) + '\n')
    return 0 if status < 300 else 1


if __name__ == '__main__':
    sys.exit(main())
