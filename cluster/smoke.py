#!/usr/bin/env python3
"""Read-only two-phone DistAI smoke preflight; never starts/stops a device."""
import argparse
import hashlib
import ipaddress
import json
from pathlib import Path
import urllib.error
import urllib.request

MODEL = 'SmolLM2-135M-Instruct-Q4_K_M.gguf'
SHA256 = '2e8040ceae7815abe0dcb3540b9995eaa1fa0d2ca9e797d0a635ae4433c68c2d'
SIZE = 105454432
LAYERS = 30


def status(host):
    url = f'http://{host}:50053/status'
    try:
        with urllib.request.urlopen(url, timeout=3) as response:
            data = response.read(262145)
            if len(data) > 262144:
                raise ValueError('status response exceeds bound')
            value = json.loads(data)
            if not isinstance(value, dict):
                raise ValueError('status must be an object')
            return value, None
    except (OSError, ValueError, urllib.error.URLError) as exc:
        return None, str(exc)


def digest(path):
    h = hashlib.sha256()
    with path.open('rb') as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b''):
            h.update(chunk)
    return h.hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--coordinator', required=True, help='registered Blackview private IPv4 address')
    parser.add_argument('--worker', required=True, help='registered Pixel private IPv4 address')
    parser.add_argument('--model', type=Path, default=Path(__file__).resolve().parent.parent / 'models' / MODEL)
    args = parser.parse_args()
    try:
        c, w = ipaddress.IPv4Address(args.coordinator), ipaddress.IPv4Address(args.worker)
        if not c.is_private or not w.is_private or c == w or c.is_loopback or w.is_loopback:
            parser.error('distinct private non-loopback IPv4 addresses required')
        model_ok = args.model.is_file() and args.model.stat().st_size == SIZE and digest(args.model) == SHA256
        cs, ce = status(str(c))
        ws, we = status(str(w))
        payload = {'model': MODEL, 'source': '', 'rpc': f'{w}:50052', 'ngl': 15, 'ts': '15', 'ctx': 2048}
        result = {
            'mode': 'read_only_preflight', 'local_model_sha256_verified': model_ok,
            'local_layer_count': LAYERS, 'coordinator_status': cs, 'coordinator_error': ce,
            'worker_status': ws, 'worker_error': we, 'proposed_post': f'http://{c}:50053/coord/start',
            'proposed_payload': payload,
            'warnings': [
                'This script did not start or stop anything and does not authorize an automatic start.',
                'Local hash does not verify the coordinator copy; check its actual file SHA-256.',
                'Verify registered identities, thermal state, leases, and coordinator-to-worker RPC reachability.',
                'A running coordinator must be stopped and verified down before POST; 202 is not readiness.',
                'Configured 15/15 layer split is a hypothesis; obtain runtime placement and participation evidence.'
            ]}
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return 0 if model_ok and cs is not None and ws is not None else 1
    except OSError as exc:
        parser.exit(1, f'preflight failed: {exc}\n')


if __name__ == '__main__':
    raise SystemExit(main())
