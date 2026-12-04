"""Batch processing over the model copies of the cluster.

Sends many prompts through the dashboard's chat route, as many at a time as there are copies, and writes
one JSON line per prompt as soon as its answer is there. The balancer spreads the requests over the phones.

usage: batch.py PROMPTS OUT.jsonl [--max-tokens N] [--think] [--parallel N] [--system TEXT]
  PROMPTS  a text file with one prompt per line, or a .jsonl file with {"id": ..., "prompt": ...} per line
  A model must be loaded as copies first (page: "Geteilt", or POST /api/pool/start).
Answers already present in OUT.jsonl (same id) are not asked again, so an interrupted run can be continued.
"""
import os
import argparse
import concurrent.futures
import json
import sys
import threading
import time
import urllib.error
import urllib.request

# Address of the dashboard; set CLUSTER_DASHBOARD=http://host:port for another controller.
BASE = os.environ.get('CLUSTER_DASHBOARD', 'http://192.168.1.10:47832').rstrip('/')
HOST = BASE.split('://', 1)[-1]
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def call(path, body=None, timeout=900):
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


def read_prompts(path):
    items = []
    with open(path, encoding='utf-8') as f:
        for number, line in enumerate(f, 1):
            line = line.strip()
            if not line:
                continue
            if path.endswith('.jsonl'):
                row = json.loads(line)
                items.append((str(row.get('id', number)), str(row['prompt'])))
            else:
                items.append((str(number), line))
    return items


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('prompts'); ap.add_argument('out')
    ap.add_argument('--max-tokens', type=int, default=256); ap.add_argument('--think', action='store_true')
    ap.add_argument('--parallel', type=int, default=0); ap.add_argument('--system', default='')
    a = ap.parse_args()
    code, state = call('/api/pool/state', timeout=20)
    ready = [m['id'] for m in ((state or {}).get('pool') or {}).get('members', []) if m.get('state') == 'ready']
    if code != 200 or not ready:
        print('no model is loaded as copies: load one on the page ("Geteilt") or with POST /api/pool/start', file=sys.stderr)
        return 2
    items = read_prompts(a.prompts)
    done = set()
    try:
        with open(a.out, encoding='utf-8') as f:
            done = {json.loads(line).get('id') for line in f if line.strip() and json.loads(line).get('status') == 200}
    except FileNotFoundError:
        pass
    todo = [(i, p) for i, p in items if i not in done]
    parallel = a.parallel or len(ready)
    print('%d prompts, %d already answered, %d copies (%s), %d at a time' % (len(items), len(items) - len(todo), len(ready), ', '.join(ready), parallel), flush=True)
    lock = threading.Lock()
    began = time.monotonic()
    counts = {'ok': 0, 'failed': 0}

    def one(item):
        ident, prompt = item
        messages = ([{'role': 'system', 'content': a.system}] if a.system else []) + [{'role': 'user', 'content': prompt[:8000]}]
        t0 = time.monotonic()
        try:
            status, body = call('/api/chat', {'device_id': ready[0], 'messages': messages, 'max_tokens': min(512, a.max_tokens), 'temperature': 0, 'think': a.think})
        except Exception as exc:
            status, body = 0, {'error': type(exc).__name__ + ': ' + str(exc)[:120]}
        row = {'id': ident, 'status': status, 'seconds': round(time.monotonic() - t0, 1), 'device': (body or {}).get('device_id'),
               'answer': (body or {}).get('content'), 'error': (body or {}).get('error'), 'prompt': prompt}
        with lock:
            counts['ok' if status == 200 else 'failed'] += 1
            with open(a.out, 'a', encoding='utf-8') as f:
                f.write(json.dumps(row, ensure_ascii=False) + '\n')
            print('%s %s %5.1f s %s' % (ident, 'ok' if status == 200 else 'FAILED ' + str(row['error']), row['seconds'], row['device'] or ''), flush=True)

    with concurrent.futures.ThreadPoolExecutor(max_workers=parallel) as pool:
        list(pool.map(one, todo))
    print('answered %d, failed %d, %.0f s in all; results in %s' % (counts['ok'], counts['failed'], time.monotonic() - began, a.out))
    return 0 if not counts['failed'] else 1


if __name__ == '__main__':
    sys.exit(main())
