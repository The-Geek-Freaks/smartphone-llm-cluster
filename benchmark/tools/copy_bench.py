"""Supervised replica benchmark (one phone at a time). Old state: read before; way back: /replica/stop + lease release.

Usage: python3 -B copy_bench.py DEVICE MODEL.gguf [--ctx 2048] [--levels 1,2,4] [--reps 2] [--npredict 96] [--status-port 50053] [--keep]
Prints one JSON line per step. Never restarts a phone, never touches a phone that holds a lease.
"""
import argparse, json, subprocess, sys, threading, time, urllib.error, urllib.request
from pathlib import Path

ROOT = Path.home() / '.local/share/phone-cluster'
sys.path.insert(0, str(ROOT / 'fleet'))
from registry import Registry  # noqa: E402

ACTOR = 'claude-replica-bench'
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
TIMEOUT = [240]
PROMPTS = [
    'Explain how a small garden changes through the seasons.',
    'Describe how a river shapes the valley it flows through over many years.',
    'Explain how bread is made from flour, water, yeast and salt.',
    'Describe what a lighthouse keeper does during a stormy night.',
    'Explain how bees find flowers and bring nectar back to the hive.',
    'Describe how a bicycle stays upright while it is moving.',
    'Explain how rain forms in clouds and falls to the ground.',
    'Describe how a carpenter builds a simple wooden table.',
]


def say(**kw):
    print(json.dumps(kw, ensure_ascii=False), flush=True)


def get(url, timeout=5):
    with OPENER.open(url, timeout=timeout) as r:
        return json.loads(r.read(1 << 20))


def post(url, body, timeout=5):
    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers={'Content-Type': 'application/json'})
    with OPENER.open(req, timeout=timeout) as r:
        return r.status, json.loads(r.read(1 << 22) or b'{}')


def health(host, port=8081):
    try:
        with OPENER.open(f'http://{host}:{port}/health', timeout=2) as r:
            return r.status == 200
    except (OSError, urllib.error.URLError):
        return False


def completion(host, prompt, npredict, out, index):
    started = time.monotonic()
    try:
        status, obj = post(f'http://{host}:8081/completion', {'prompt': prompt, 'n_predict': npredict, 'temperature': 0, 'seed': 1,
                                                            'cache_prompt': False, 'ignore_eos': True, 'stream': False}, timeout=TIMEOUT[0])
        t = obj.get('timings') or {}
        out[index] = {'ok': True, 'start': started, 'end': time.monotonic(), 'predicted_n': t.get('predicted_n'), 'decode_tps': t.get('predicted_per_second'),
                      'prompt_n': t.get('prompt_n'), 'prompt_ms': t.get('prompt_ms'), 'predicted_ms': t.get('predicted_ms')}
    except Exception as exc:  # recorded, the batch continues
        out[index] = {'ok': False, 'start': started, 'end': time.monotonic(), 'error': type(exc).__name__ + ':' + str(exc)[:80]}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('device'); ap.add_argument('model')
    ap.add_argument('--ctx', type=int, default=2048); ap.add_argument('--levels', default='1,2,4'); ap.add_argument('--reps', type=int, default=2)
    ap.add_argument('--npredict', type=int, default=96); ap.add_argument('--status-port', type=int, default=50053)
    ap.add_argument('--keep', action='store_true', help='leave the replica running and the lease held (prints the token)')
    ap.add_argument('--manual-bin', default='', help='start llama-server by hand through adb instead of the app (thread experiment)')
    ap.add_argument('--manual-args', default='')
    ap.add_argument('--as-shell', action='store_true', help='manual server runs as the adb shell user from /data/local/tmp')
    ap.add_argument('--request-timeout', type=int, default=240)
    a = ap.parse_args()
    TIMEOUT[0] = a.request_timeout
    reg = Registry(ROOT / 'state/registry.json')
    transport = reg.read().get(a.device)
    if not isinstance(transport, str):
        say(step='abort', reason='unregistered'); return 2
    host = transport.rsplit(':', 1)[0]
    serial = reg.device_identity(a.device)['serial']
    status_url = f'http://{host}:{a.status_port}'
    before = get(status_url + '/status')
    say(step='before', device=a.device, **{k: before.get(k) for k in ('canCoord', 'variant', 'worker', 'coordinator', 'replica', 'replicaState', 'free', 'ram', 'battery', 'charging', 'tempC')})
    if before.get('canCoord') is not True or before.get('coordinator') is not False or before.get('replica') is not False:
        say(step='abort', reason='phone is not free for a replica'); return 2
    if reg.lease(serial):
        say(step='abort', reason='phone holds a lease', actor=reg.lease(serial).get('actor')); return 2
    lease = reg.claim(serial, ACTOR, 3600)
    say(step='lease', actor=ACTOR)
    started_replica = False; manual = None
    try:
        deadline = time.monotonic() + 420; ready = False; last = None
        if a.manual_bin:
            data = '/data/user/0/com.distai.app'
            if a.as_shell:
                inner = ('export HOME=/data/local/tmp TMPDIR=/data/local/tmp LLAMA_CACHE=/data/local/tmp; exec ' + a.manual_bin + ' -m /sdcard/Android/data/com.distai.app/files/models/' + a.model
                         + ' ' + a.manual_args + ' --host 0.0.0.0 --port 8081')
            else:
                inner = ('export HOME=' + data + '/files TMPDIR=' + data + '/cache LLAMA_CACHE=' + data + '/cache; exec ' + a.manual_bin + ' -m /storage/emulated/0/Android/data/com.distai.app/files/models/' + a.model
                         + ' ' + a.manual_args + ' --host 0.0.0.0 --port 8081')
            if any(ch in inner for ch in '"$`\''):
                say(step='abort', reason='unsafe character in manual command'); return 2
            argv = ['adb', '-s', transport, 'shell', inner if a.as_shell else 'run-as com.distai.app sh -c "' + inner + '"']
            manual_log = open('/tmp/lb_manual_server.log', 'wb')
            manual = subprocess.Popen(argv, stdout=manual_log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
            say(step='manual_start', args=a.manual_args)
            while time.monotonic() < deadline and manual.poll() is None:
                if health(host):
                    ready = True; break
                time.sleep(2)
            if manual.poll() is not None:
                say(step='manual_exit', code=manual.returncode)
        else:
            code, answer = post(status_url + '/replica/start', {'model': a.model, 'source': '', 'ctx': a.ctx})
            started_replica = True
            say(step='replica_start', http=code, answer=answer)
            while time.monotonic() < deadline:
                st = get(status_url + '/status')
                if st.get('replicaState') != last:
                    last = st.get('replicaState'); say(step='state', replicaState=last)
                if str(last).startswith('errore'):
                    break
                if st.get('replicaReady') is True and health(host):
                    ready = True; break
                time.sleep(2)
        if not ready:
            say(step='abort', reason='replica not ready', replicaState=last); return 3
        props = get(f'http://{host}:8081/props')
        say(step='ready', load_seconds=round(420 - (deadline - time.monotonic()), 1), total_slots=props.get('total_slots'),
            n_ctx=(props.get('default_generation_settings') or {}).get('n_ctx'), model=str(props.get('model_alias') or props.get('model_path'))[-60:])
        try:
            listing = subprocess.run(['adb', '-s', transport, 'shell', 'run-as', 'com.distai.app', 'ps', '-A', '-o', 'PID,ARGS'], capture_output=True, timeout=6).stdout.decode('utf8', 'replace')
            for line in listing.splitlines():
                if 'libllamaserver' in line:
                    say(step='argv', argv=' '.join(line.split()[1:])[-420:])
        except Exception as exc:
            say(step='argv', error=type(exc).__name__)
        slots = props.get('total_slots') or 1
        for k in [int(x) for x in a.levels.split(',')]:
            if k > slots:
                say(step='skip', parallel=k, reason='more than slots'); continue
            for rep in range(a.reps):
                st = get(status_url + '/status')
                if isinstance(st.get('tempC'), (int, float)) and st['tempC'] >= 43:
                    say(step='abort', reason='battery temperature', tempC=st['tempC']); return 4
                out = [None] * k
                threads = [threading.Thread(target=completion, args=(host, PROMPTS[(i + rep) % len(PROMPTS)], a.npredict, out, i)) for i in range(k)]
                t0 = time.monotonic()
                for t in threads: t.start()
                for t in threads: t.join()
                wall = time.monotonic() - t0
                good = [o for o in out if o and o['ok'] and o.get('predicted_n')]
                tokens = sum(o['predicted_n'] for o in good)
                say(step='batch', parallel=k, rep=rep + 1, ok=len(good), wall_s=round(wall, 2), tokens=tokens,
                    wall_tps=round(tokens / wall, 2) if wall else None,
                    decode_tps_sum=round(sum(o['decode_tps'] or 0 for o in good), 2),
                    decode_tps_each=[round(o['decode_tps'], 2) if o.get('decode_tps') else None for o in out if o],
                    prompt_ms=[round(o['prompt_ms']) if o.get('prompt_ms') else None for o in out if o],
                    errors=[o.get('error') for o in out if o and not o['ok']], tempC=st.get('tempC'), free=st.get('free'))
                if len(good) < k:
                    say(step='abort', reason='a request failed or timed out'); return 5
        if a.keep:
            say(step='kept', token=lease['token'], serial_sha='-'); started_replica = False; return 0
        return 0
    finally:
        if manual is not None:
            manual.terminate()
            try: manual.wait(10)
            except subprocess.TimeoutExpired: manual.kill()
            time.sleep(2)
            who = [] if a.as_shell else ['run-as', 'com.distai.app']
            left = subprocess.run(['adb', '-s', transport, 'shell', *who, 'ps', '-A', '-o', 'PID,NAME'], capture_output=True, timeout=8).stdout.decode('utf8', 'replace')
            names = ('llsrv_test',) if a.as_shell else ('libllamaserver',)
            pids = [line.split()[0] for line in left.splitlines() if any(n in line for n in names)]
            for pid in pids:
                subprocess.run(['adb', '-s', transport, 'shell', *who, 'kill', pid], capture_output=True, timeout=8)
            time.sleep(2 if pids else 0)
            say(step='manual_stop', killed_leftover=pids, port_closed=not health(host))
        if started_replica:
            try:
                post(status_url + '/replica/stop', {})
                deadline = time.monotonic() + 40; gone = False
                while time.monotonic() < deadline:
                    st = get(status_url + '/status')
                    if st.get('replica') is False and not health(host):
                        gone = True; break
                    time.sleep(1)
                say(step='replica_stop', confirmed=gone, free=st.get('free'), tempC=st.get('tempC'))
            except Exception as exc:
                say(step='replica_stop', confirmed=False, error=type(exc).__name__)
        if not a.keep or started_replica:
            try:
                reg.release(serial, ACTOR, lease['token']); say(step='lease_released')
            except Exception as exc:
                say(step='lease_release_failed', error=str(exc)[:80])


if __name__ == '__main__':
    sys.exit(main())
