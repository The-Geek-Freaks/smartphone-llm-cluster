"""Load test through the dashboard's chat route. Usage: pool_load.py DEVICE_ID CONCURRENCY TOTAL [MAX_TOKENS]"""
import os
import concurrent.futures, json, sys, time, urllib.error, urllib.request

# Address of the dashboard; set CLUSTER_DASHBOARD=http://host:port for another controller.
BASE = os.environ.get('CLUSTER_DASHBOARD', 'http://192.168.1.10:47832').rstrip('/')
HOST = BASE.split('://', 1)[-1]
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
PROMPTS = ['Explain how a small garden changes through the seasons.', 'Describe how a river shapes a valley over many years.', 'Explain how bread is made from flour, water, yeast and salt.',
           'Describe what a lighthouse keeper does during a storm.', 'Explain how bees find flowers and bring nectar home.', 'Describe how a bicycle stays upright while moving.',
           'Explain how rain forms in clouds.', 'Describe how a carpenter builds a simple table.']


def call(path, body=None, timeout=300):
    headers = {'Host': HOST}
    data = None
    if body is not None:
        headers.update({'Origin': 'http://' + HOST, 'Content-Type': 'application/json'}); data = json.dumps(body).encode()
    try:
        with OPENER.open(urllib.request.Request(BASE + path, data=data, headers=headers), timeout=timeout) as r:
            return r.status, json.loads(r.read(1 << 22) or b'null')
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read(1 << 20) or b'null')


def one(i, device, limit):
    began = time.monotonic()
    status, body = call('/api/chat', {'device_id': device, 'messages': [{'role': 'user', 'content': PROMPTS[i % len(PROMPTS)]}], 'max_tokens': limit, 'temperature': 0})
    return {'status': status, 'seconds': time.monotonic() - began, 'device': (body or {}).get('device_id'), 'chars': len((body or {}).get('content') or ''), 'error': (body or {}).get('error')}


device, k, total = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])
limit = int(sys.argv[4]) if len(sys.argv) > 4 else 128
t0 = time.monotonic()
with concurrent.futures.ThreadPoolExecutor(max_workers=k) as pool:
    results = list(pool.map(lambda i: one(i, device, limit), range(total)))
wall = time.monotonic() - t0
time.sleep(1)
_, snap = call('/api/ui/snapshot')
recent = (snap.get('llm') or {}).get('requests', [])[:total]
tokens = sum(r.get('tokens') or 0 for r in recent if r.get('status') == 'done')
by = {}
for r in results:
    by[r['device']] = by.get(r['device'], 0) + 1
rates = {}
for r in recent:
    if r.get('tokPerSec'):
        rates.setdefault(r['route'][0], []).append(r['tokPerSec'])
_, state = call('/api/pool/state')
print(json.dumps({'concurrency': k, 'requests': total, 'ok': sum(1 for r in results if r['status'] == 200), 'errors': sorted({str(r['status']) + ':' + str(r['error']) for r in results if r['status'] != 200}),
                  'wall_s': round(wall, 2), 'tokens_logged': tokens, 'logged_requests': len(recent), 'tokens_per_second_wall': round(tokens / wall, 2) if wall else None,
                  'served_by': by, 'decode_rate_by_device': {k2: round(sum(v) / len(v), 1) for k2, v in rates.items()},
                  'latency_s': {'min': round(min(r['seconds'] for r in results), 2), 'max': round(max(r['seconds'] for r in results), 2)},
                  'lb': {x: (state.get('lb') or {}).get(x) for x in ('strategy', 'queue', 'tokensPerSecond', 'shares')}}, ensure_ascii=False))
