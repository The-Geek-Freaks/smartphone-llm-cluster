"""Time chat requests through the model that is split over phones (the dashboard's chat route).

usage: split_chat.py [REQUESTS] [MAX_TOKENS] [PAUSE_SECONDS]
Prints the layer split, then per request: status, seconds and tokens per second end to end (token limit
divided by the wall time, so prompt reading and any wait for a warm phone are included), and for a
refused request the check that refused it.
"""
import os
import json
import sys
import time
import urllib.error
import urllib.request

# Address of the dashboard; set CLUSTER_DASHBOARD=http://host:port for another controller.
BASE = os.environ.get('CLUSTER_DASHBOARD', 'http://192.168.1.10:47832').rstrip('/')
HOST = BASE.split('://', 1)[-1]
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
PROMPT = 'Explain in about 120 words how a heat pump works.'


def call(path, body=None, timeout=20):
    headers = {'Host': HOST}
    data = None
    if body is not None:
        headers.update({'Origin': 'http://' + HOST, 'Content-Type': 'application/json'})
        data = json.dumps(body).encode()
    try:
        with OPENER.open(urllib.request.Request(BASE + path, data=data, headers=headers), timeout=timeout) as r:
            return r.status, json.loads(r.read(1 << 22) or b'null')
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read(1 << 20) or b'null')


def main():
    requests = int(sys.argv[1]) if len(sys.argv) > 1 else 2
    limit = int(sys.argv[2]) if len(sys.argv) > 2 else 160
    pause = float(sys.argv[3]) if len(sys.argv) > 3 else 8
    code, state = call('/api/cluster/state')
    plan = (state or {}).get('plan') or {}
    head = plan.get('coordinator_device_id')
    if (state or {}).get('state') != 'active' or not head:
        print('no split model is running:', (state or {}).get('state'))
        return 2
    print('model', (plan.get('model') or {}).get('id'), '| layers', ', '.join('%s %s' % (a['device_id'], a.get('planned_layers')) for a in plan.get('assignments', [])))
    failed = 0
    for n in range(1, requests + 1):
        began = time.monotonic()
        code, body = call('/api/chat', {'device_id': head, 'messages': [{'role': 'user', 'content': PROMPT}], 'max_tokens': limit, 'temperature': 0}, timeout=900)
        took = time.monotonic() - began
        body = body or {}
        if code == 200:
            words = len(str(body.get('content') or '').split())
            print('request %d: ok, %.1f s, %d words, about %.2f tok/s at %d tokens' % (n, took, words, limit / took, limit), flush=True)
        else:
            failed += 1
            print('request %d: REFUSED %s %s reason=%s after %.1f s' % (n, code, body.get('error'), body.get('reason'), took), flush=True)
        if n < requests:
            time.sleep(pause)
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
