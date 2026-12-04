"""Live check of the rule "Schnelle Weiche" (simple question -> smaller model).

usage: route_probe.py
Needs one model running as copies and another one split over phones. Sends a simple and a hard question
to each side with 'route': 'auto' and prints which model answered and what the switch reported.
"""
import json
import sys
import time
import urllib.error
import urllib.request

sys.path.insert(0, __file__.rsplit('/', 1)[0])
import split_chat as sc

QUESTIONS = (('simple', 'Wie heißt die Hauptstadt von Frankreich?'), ('hard', 'Warum ist der Himmel blau? Antworte in zwei Sätzen.'))


def ask(device, text, route):
    body = json.dumps({'device_id': device, 'messages': [{'role': 'user', 'content': text}], 'max_tokens': 48, 'temperature': 0, 'route': route}).encode()
    headers = {'Host': sc.HOST, 'Origin': 'http://' + sc.HOST, 'Content-Type': 'application/json'}
    began = time.monotonic()
    try:
        with sc.OPENER.open(urllib.request.Request(sc.BASE + '/api/chat', data=body, headers=headers), timeout=600) as r:
            data = json.loads(r.read(1 << 22))
            return r.status, data, r.headers.get('X-Cluster-Route'), r.headers.get('X-Cluster-Model'), time.monotonic() - began
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read(1 << 20) or b'null'), e.headers.get('X-Cluster-Route'), e.headers.get('X-Cluster-Model'), time.monotonic() - began


def main():
    code, pool = sc.call('/api/pool/state')
    members = [m['id'] for m in ((pool or {}).get('pool') or {}).get('members', []) if m.get('state') == 'ready']
    code, state = sc.call('/api/cluster/state')
    head = ((state or {}).get('plan') or {}).get('coordinator_device_id')
    if not members or not head or (state or {}).get('state') != 'active':
        print('needs copies and a split model: copies', members, '| split coordinator', head)
        return 2
    print('copies', ((pool or {}).get('pool') or {}).get('model_id'), 'on', ', '.join(members), '| split', ((state.get('plan') or {}).get('model') or {}).get('id'), 'led by', head)
    wrong = 0
    for sent_to, device in (('split', head), ('copies', members[0])):
        for kind, text in QUESTIONS:
            status, data, route, model, took = ask(device, text, 'auto')
            data = data or {}
            print('sent to %-6s %-6s -> %s | answered by %s on %s | switch: %s | %.1f s | %s' % (
                sent_to, kind, status, data.get('model'), data.get('device_id'), route, took, str(data.get('content') or data)[:70].replace('\n', ' ')), flush=True)
            if status != 200 or not (route or '').startswith(kind) or data.get('model') != model:
                wrong += 1
            time.sleep(2)
    status, data, route, model, took = ask(head, QUESTIONS[0][1], 'fixed')
    print('fixed route to the split -> %s | answered by %s | switch: %s | %.1f s' % (status, (data or {}).get('model'), route, took))
    return 1 if wrong else 0


if __name__ == '__main__':
    sys.exit(main())
