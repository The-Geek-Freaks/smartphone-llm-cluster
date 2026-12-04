"""Watch the phones of a split model while one chat request runs and for a while after it.

usage: split_worker_watch.py [MAX_TOKENS] [SECONDS_AFTER]
Prints every change of worker / workerClients / tempC per phone with the time relative to the end of the
request. Shows what the dashboard's admission check sees right after a request (04.12.2026: a second
request within about 10 s was refused with reason worker_unavailable).
"""
import json
import subprocess
import sys
import threading
import time
import urllib.request

sys.path.insert(0, __file__.rsplit('/', 1)[0])
import split_chat as sc

CONTROL = 'state/dashboard-cluster-control.json'


def status(host, port):
    try:
        with sc.OPENER.open('http://%s:%s/status' % (host, port), timeout=3) as r:
            s = json.loads(r.read(1 << 20))
        return (s.get('worker'), s.get('workerClients'), s.get('tempC'))
    except Exception as exc:
        return ('ERR', type(exc).__name__, None)


def thermal(transport):
    try:
        out = subprocess.run(['adb', '-s', transport, 'shell', 'dumpsys thermalservice | grep -m1 "Thermal Status"'], capture_output=True, text=True, timeout=6, stdin=subprocess.DEVNULL).stdout.strip()
        return out[-1:] if out else '?'
    except Exception as exc:
        return type(exc).__name__


def main():
    limit = int(sys.argv[1]) if len(sys.argv) > 1 else 96
    after = float(sys.argv[2]) if len(sys.argv) > 2 else 30
    control = json.load(open(CONTROL))
    members = {name: (b['transport'], b['transport'].rsplit(':', 1)[0], b['ports']['status']) for name, b in control['bindings'].items()}
    code, state = sc.call('/api/cluster/state')
    head = ((state or {}).get('plan') or {}).get('coordinator_device_id')
    done = {}

    def ask():
        began = time.monotonic()
        code, body = sc.call('/api/chat', {'device_id': head, 'messages': [{'role': 'user', 'content': sc.PROMPT}], 'max_tokens': limit, 'temperature': 0}, timeout=900)
        done.update(at=time.monotonic(), code=code, took=time.monotonic() - began, reason=(body or {}).get('reason'))

    thread = threading.Thread(target=ask)
    thread.start()
    began = time.monotonic()
    last = {}
    while True:
        end = done.get('at')
        now = time.monotonic()
        if end and now - end > after:
            break
        for name, (transport, host, port) in members.items():
            seen = status(host, port) + ((thermal(transport),) if end else ())
            key = seen[:2] + seen[3:]
            if last.get(name) != key:
                last[name] = key
                stamp = 'after %+5.1f s' % (now - end) if end else 'during %5.1f s' % (now - began)
                print('%s  %-12s worker=%s clients=%s temp=%s thermal=%s' % (stamp, name, seen[0], seen[1], seen[2], seen[3] if len(seen) > 3 else '-'), flush=True)
        if end and 'said' not in done:
            done['said'] = True
            print('--- request ended: status %s after %.1f s, reason %s ---' % (done['code'], done['took'], done['reason']), flush=True)
        time.sleep(1)
    thread.join()
    return 0


if __name__ == '__main__':
    sys.exit(main())
