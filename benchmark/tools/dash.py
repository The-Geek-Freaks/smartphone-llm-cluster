"""Dashboard helper: dash.py state | action TYPE [ID] [key=value ...] | wait [seconds] | get PATH | post PATH JSON."""
import os
import json, sys, time, urllib.error, urllib.request

# Address of the dashboard; set CLUSTER_DASHBOARD=http://host:port for another controller.
BASE = os.environ.get('CLUSTER_DASHBOARD', 'http://192.168.1.10:47832').rstrip('/')
HOST = BASE.split('://', 1)[-1]
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def call(path, body=None, timeout=20, accept=None):
    headers = {'Host': HOST}
    data = None
    if body is not None:
        headers.update({'Origin': 'http://' + HOST, 'Content-Type': 'application/json'}); data = json.dumps(body).encode()
    if accept: headers['Accept'] = accept
    try:
        with OPENER.open(urllib.request.Request(BASE + path, data=data, headers=headers), timeout=timeout) as r:
            return r.status, json.loads(r.read(1 << 22) or b'null')
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read(1 << 20) or b'null')


def state():
    code, s = call('/api/cluster/state')
    plan = s.get('plan') or {}
    return {'state': s.get('state'), 'instance_id': s.get('instance_id'), 'model': (plan.get('model') or {}).get('id'),
            'devices': [a['device_id'] for a in plan.get('assignments', [])], 'runtime': (s.get('runtime') or {}).get('state'), 'detail': (s.get('runtime') or {}).get('detail')}


def tasks():
    code, s = call('/api/ui/snapshot')
    return s.get('tasks', [])[:3], s


cmd = sys.argv[1]
if cmd == 'state':
    print(json.dumps(state()))
elif cmd == 'action':
    payload = {}
    if len(sys.argv) > 3 and '=' not in sys.argv[3]: payload['id'] = sys.argv[3]
    for item in sys.argv[3:]:
        if '=' in item:
            k, v = item.split('=', 1)
            try: payload[k] = json.loads(v)
            except ValueError: payload[k] = v
    print(json.dumps(call('/api/ui/action', {'type': sys.argv[2], 'payload': payload}), ensure_ascii=False))
elif cmd == 'wait':
    deadline = time.monotonic() + (int(sys.argv[2]) if len(sys.argv) > 2 else 240); last = None
    while time.monotonic() < deadline:
        t, _ = tasks()
        head = t[0] if t else {}
        key = (head.get('status'), head.get('step'), head.get('target'))
        if key != last:
            last = key; print(json.dumps({k: head.get(k) for k in ('title', 'status', 'step', 'target', 'progress')}, ensure_ascii=False), flush=True)
        if head.get('status') in ('ok', 'error'): break
        time.sleep(2)
    print(json.dumps(state()))
elif cmd == 'get':
    code, body = call(sys.argv[2])
    print(code, json.dumps(body, ensure_ascii=False)[:int(sys.argv[3]) if len(sys.argv) > 3 else 1500])
elif cmd == 'post':
    code, body = call(sys.argv[2], json.loads(sys.argv[3]) if len(sys.argv) > 3 else {}, timeout=int(sys.argv[4]) if len(sys.argv) > 4 else 60)
    print(code, json.dumps(body, ensure_ascii=False)[:2500])
