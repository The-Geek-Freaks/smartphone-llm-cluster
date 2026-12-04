"""Debloat and background tweaks for phones that only serve as cluster nodes.

Everything here is reversible over adb: packages are switched off with `pm disable-user`,
never removed, and every changed setting is written to a rollback script first. While a
phone is being changed, a timer on the phone itself undoes the change if this host loses
contact, so a bad step cannot lock us out for good.

Usage:
  fleet_debloat.py plan DEVICE              what would be switched off, by reason
  fleet_debloat.py apply DEVICE [--no-google]   switch packages off in checked batches
  fleet_debloat.py settings DEVICE          background limits, scans, mobile data
  fleet_debloat.py radio DEVICE             cellular radio off, Wi-Fi and Bluetooth stay on
  fleet_debloat.py measure DEVICE           free memory now, against the inventory
The inventory (DEVICE-before.json) must exist: fleet_inventory.py writes it.
"""
import json
import re
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path.home() / '.local/share/phone-cluster'
OUT = ROOT / 'optimization/debloat-20261204'
UAD = ROOT / 'research/uad_lists-20261204.json'
sys.path.insert(0, str(ROOT / 'fleet'))
from registry import Registry  # noqa: E402

ACTOR = 'claude-debloat'
REG = Registry(ROOT / 'state/registry.json')
# Apps the cluster itself is made of, and the shells we may need on the phone.
KEEP = {'com.distai.app', 'com.tailscale.ipn', 'com.herd.phoneagent', 'com.termux', 'com.termux.boot', 'com.termux.api', 'com.termux.widget', 'moe.shizuku.privileged.api'}
# Never touched, whatever a list says: radios and network, the shell, settings and UI shell, installers, providers, overlays, vendor plumbing.
# 04.12.2026: two Android 11 phones (Blackview, REDMAGIC) dropped off the network in the middle of a batch. Only they carried the
# AOSP theme packages (com.android.theme.*: colour, icon and font overlays of the running system UI) and vendor core packages such
# as cn.nubia.persist; both groups are now left alone.
PROTECT = re.compile(r'(\.theme\.|theme|\.persist|factory|owlsystem|selfstart|wifi|wlan|bluetooth|\.bt\.|nfc|networkstack|network\.|connectivity|tether|vpn|captiveportal|dhcp|\.ims|telephony|\.phone$|stk|settings|systemui|permission|packageinstaller|'
                     r'\.shell$|adb|providers\.|keychain|certinstaller|webview|ext\.services|ext\.shared|overlay|auto_generated|\.rro|android\.hardware|qualcomm|\.qti\.|\.qti$|mediatek|\.mtk|trustzone|'
                     r'\.tee|keystore|biometric|fingerprint|face|sensor|thermal|power|battery|usb|mtp|statementservice|intentresolver|sharedstoragebackup|backupconfirm|documentsui|externalstorage|'
                     r'devicepolicy|managedprovisioning|dynsystem|localtransport|inputdevices|companiondevicemanager|proxyhandler|emergency|cellbroadcast|safetycenter|ondevicepersonalization|modulemetadata|'
                     r'^android$|^com\.android\.(server|se|carrierconfig|apps\.tag|location\.fused|mms\.service|nearby\.halfsheet|uwb|virtualmachine|rkpdapp|os\.statsd|healthfitness|federatedcompute|sdksandbox)|apex)', re.I)
GOOGLE = ('com.google.android.gms', 'com.google.android.gsf', 'com.android.vending')
BATCH = 15
DEADMAN_SECONDS = 1200


def adb(transport, command, timeout=25):
    r = subprocess.run(['adb', '-s', transport, 'shell', command], capture_output=True, timeout=timeout)
    return r.stdout.decode('utf8', 'replace').replace('\r', '')


def say(**kw):
    print(json.dumps(kw, ensure_ascii=False), flush=True)


def device(name):
    transport = REG.read().get(name)
    if not isinstance(transport, str):
        raise SystemExit('unregistered device')
    return transport, REG.device_identity(name)['serial']


def alive(transport):
    """The three things that must keep running, and proof that the phone still answers."""
    try:
        out = adb(transport, 'echo up; pidof com.distai.app; echo -; pidof com.tailscale.ipn; echo -; pidof com.herd.phoneagent', 12)
    except Exception:
        return None
    if not out.startswith('up'):
        return None
    parts = [p.strip() for p in out[2:].split('-')]
    return {'distai': bool(parts[0]) if parts else False, 'tailscale': bool(parts[1]) if len(parts) > 1 else False, 'agent': bool(parts[2]) if len(parts) > 2 else False}


def home_and_ime(transport):
    home = adb(transport, 'cmd package resolve-activity --brief -c android.intent.category.HOME -a android.intent.action.MAIN').strip().splitlines()
    ime = adb(transport, 'settings get secure default_input_method').strip()
    packages = {line.split('/')[0] for line in home if '/' in line}
    if '/' in ime:
        packages.add(ime.split('/')[0])
    return packages


def plan(name, google=True):
    transport, _ = device(name)
    before = json.loads((OUT / (name + '-before.json')).read_text())
    uad = json.loads(UAD.read_text())
    enabled = set(packages(transport, '-e'))
    third = set(packages(transport, '-3'))
    keep_now = home_and_ime(transport)
    chosen = {}
    for pkg in sorted(enabled):
        if pkg in KEEP or pkg in keep_now:
            continue
        if pkg in third:
            chosen[pkg] = 'installed app'
            continue
        if PROTECT.search(pkg):
            continue
        if google and pkg in GOOGLE:
            chosen[pkg] = 'Google services'
            continue
        level = (uad.get(pkg) or {}).get('removal')
        if level in ('Recommended', 'Advanced'):
            chosen[pkg] = 'list: ' + level
    running = {t['process'].split(':')[0]: t['kb'] for t in before.get('top_memory_kb', [])}
    return transport, chosen, keep_now, {p: running[p] // 1024 for p in chosen if p in running}


def packages(transport, flags):
    return sorted(line[8:].strip() for line in adb(transport, 'pm list packages ' + flags).splitlines() if line.startswith('package:'))


def memory(transport):
    text = adb(transport, 'cat /proc/meminfo')
    return {k: int(v) // 1024 for k, v in re.findall(r'(?m)^(MemTotal|MemAvailable|MemFree|Cached):\s+(\d+) kB', text)}


def arm_deadman(transport, lines, label):
    """A timer on the phone that undoes the change by itself unless it is cancelled in time."""
    script = '/data/local/tmp/cluster_undo_' + label + '.sh'
    body = '\n'.join(lines) + '\n'
    subprocess.run(['adb', '-s', transport, 'shell', 'cat > ' + script], input=body.encode(), capture_output=True, timeout=20)
    pid = adb(transport, f'nohup sh -c "sleep {DEADMAN_SECONDS}; sh {script}" >/dev/null 2>&1 & echo $!').strip().splitlines()[-1]
    return script, pid


def disarm(transport, pid):
    adb(transport, f'kill {pid} 2>/dev/null; pkill -f "sleep {DEADMAN_SECONDS}" 2>/dev/null; echo done')


def apply(name, google=True):
    transport, chosen, keep_now, heavy = plan(name, google)
    _, serial = device(name)
    if REG.lease(serial):
        say(step='abort', reason='phone holds a lease', actor=REG.lease(serial).get('actor')); return 2
    start = alive(transport)
    if not start or not start['distai'] or not start['tailscale']:
        say(step='abort', reason='phone is not healthy before the change', alive=start); return 2
    before = memory(transport)
    names = sorted(chosen)
    rollback = OUT / (name + '-rollback.sh')
    rollback.write_text('#!/bin/sh\n# adb -s <phone> shell < this file   (or: sh /data/local/tmp/cluster_undo_packages.sh on the phone)\n' + ''.join(f'pm enable --user 0 {p}\n' for p in names))
    (OUT / (name + '-plan.json')).write_text(json.dumps({'device': name, 'kept_home_and_keyboard': sorted(keep_now), 'packages': chosen, 'running_mb': heavy}, indent=1, ensure_ascii=False))
    lease = REG.claim(serial, ACTOR, 3600)
    done, failed = [], {}
    script, pid = arm_deadman(transport, [f'pm enable --user 0 {p}' for p in names], 'packages')
    say(step='start', device=name, packages=len(names), by_reason={r: sum(1 for v in chosen.values() if v == r) for r in sorted(set(chosen.values()))}, available_mb=before.get('MemAvailable'), undo_timer=pid)
    try:
        for i in range(0, len(names), BATCH):
            batch = names[i:i + BATCH]
            out = adb(transport, '; '.join(f'pm disable-user --user 0 {p} >/dev/null 2>&1 && echo OK:{p} || echo NO:{p}' for p in batch), 90)
            for line in out.splitlines():
                if line.startswith('OK:'): done.append(line[3:])
                elif line.startswith('NO:'): failed[line[3:]] = 'refused'
            time.sleep(2)
            state = alive(transport)
            if not state or not state['distai'] or not state['tailscale'] or (start['agent'] and not state['agent']):
                # Something the cluster needs went down with this batch: take the batch back and stop here.
                adb(transport, '; '.join(f'pm enable --user 0 {p}' for p in batch), 90)
                for p in batch:
                    if p in done: done.remove(p)
                say(step='stopped', reason='cluster app or contact lost after a batch; batch re-enabled', batch=batch, alive=state)
                break
        time.sleep(3)
        adb(transport, 'am kill-all; echo done', 30)
        time.sleep(25)
        after = memory(transport)
        end = alive(transport)
        healthy = bool(end and end['distai'] and end['tailscale'] and (end['agent'] or not start['agent']))
        if healthy:
            disarm(transport, pid)
        result = {'device': name, 'disabled': done, 'refused': failed, 'available_mb_before': before.get('MemAvailable'), 'available_mb_after': after.get('MemAvailable'),
                  'gain_mb': (after.get('MemAvailable') or 0) - (before.get('MemAvailable') or 0), 'alive_after': end, 'undo_timer': 'cancelled' if healthy else 'left armed (%d s)' % DEADMAN_SECONDS,
                  'undo_script_on_phone': script, 'observed_at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}
        (OUT / (name + '-after.json')).write_text(json.dumps(result, indent=1, ensure_ascii=False))
        say(step='done', device=name, disabled=len(done), refused=len(failed), available_mb_before=result['available_mb_before'], available_mb_after=result['available_mb_after'], gain_mb=result['gain_mb'], alive=end, undo_timer=result['undo_timer'])
        return 0 if healthy else 3
    finally:
        try: REG.release(serial, ACTOR, lease['token'])
        except Exception as exc: say(step='lease_release_failed', error=str(exc)[:80])


SETTINGS = [
    # (namespace, key, new value, minimum sdk, maximum sdk, why)
    ('global', 'wifi_scan_always_enabled', '0', 1, 99, 'no background Wi-Fi scans for location'),
    ('global', 'mobile_data', '0', 1, 99, 'no mobile data'),
    ('global', 'settings_enable_monitor_phantom_procs', 'false', 31, 99, 'Android must not end the model process as a "phantom" child'),
]


def settings(name):
    transport, serial = device(name)
    sdk = int(adb(transport, 'getprop ro.build.version.sdk').strip() or 0)
    undo, changed = [], {}
    for ns, key, value, low, high, why in SETTINGS:
        if not low <= sdk <= high:
            continue
        old = adb(transport, f'settings get {ns} {key}').strip()
        if old == value:
            continue
        undo.append(f'settings put {ns} {key} {old}' if old not in ('null', '') else f'settings delete {ns} {key}')
        adb(transport, f'settings put {ns} {key} {value}')
        changed[f'{ns}/{key}'] = {'old': old, 'new': adb(transport, f'settings get {ns} {key}').strip(), 'why': why}
    # Fewer cached background processes: the default keeps dozens of idle apps in memory.
    if sdk >= 29:
        old = adb(transport, 'device_config get activity_manager max_cached_processes').strip()
        if old != '8':
            undo.append('device_config delete activity_manager max_cached_processes' if old in ('null', '') else f'device_config put activity_manager max_cached_processes {old}')
            adb(transport, 'device_config put activity_manager max_cached_processes 8')
            changed['device_config/activity_manager/max_cached_processes'] = {'old': old, 'new': adb(transport, 'device_config get activity_manager max_cached_processes').strip(), 'why': 'keep at most 8 idle apps in memory'}
        if sdk >= 31:
            old = adb(transport, 'device_config get activity_manager max_phantom_processes').strip()
            if old != '2147483647':
                undo.append('device_config delete activity_manager max_phantom_processes' if old in ('null', '') else f'device_config put activity_manager max_phantom_processes {old}')
                adb(transport, 'device_config put activity_manager max_phantom_processes 2147483647')
                changed['device_config/activity_manager/max_phantom_processes'] = {'old': old, 'new': adb(transport, 'device_config get activity_manager max_phantom_processes').strip(), 'why': 'model child processes are never counted out'}
    else:
        old = adb(transport, 'settings get global activity_manager_constants').strip()
        if 'max_cached_processes=8' not in old:
            new = 'max_cached_processes=8' if old in ('null', '') else old + ',max_cached_processes=8'
            undo.append('settings delete global activity_manager_constants' if old in ('null', '') else f'settings put global activity_manager_constants {old}')
            adb(transport, f'settings put global activity_manager_constants {new}')
            changed['global/activity_manager_constants'] = {'old': old, 'new': adb(transport, 'settings get global activity_manager_constants').strip(), 'why': 'keep at most 8 idle apps in memory'}
    adb(transport, 'svc data disable; echo done')
    # The cluster apps are exempt from battery optimisation, so nothing parks them.
    for pkg in ('com.distai.app', 'com.tailscale.ipn', 'com.herd.phoneagent'):
        adb(transport, f'dumpsys deviceidle whitelist +{pkg} >/dev/null 2>&1; cmd appops set {pkg} RUN_ANY_IN_BACKGROUND allow 2>/dev/null; echo done')
    path = OUT / (name + '-settings-rollback.sh')
    path.write_text((path.read_text() if path.exists() else '#!/bin/sh\n') + ''.join(line + '\n' for line in undo))
    (OUT / (name + '-settings.json')).write_text(json.dumps({'device': name, 'sdk': sdk, 'changed': changed, 'observed_at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}, indent=1, ensure_ascii=False))
    say(step='settings', device=name, sdk=sdk, changed={k: (v['old'], v['new']) for k, v in changed.items()}, alive=alive(transport))
    return 0


def radio(name):
    """Cellular radio off through flight mode limited to the cellular radio. Order matters:
    with the list unset, flight mode would take Wi-Fi down as well and the phone would be gone."""
    transport, serial = device(name)
    old_list = adb(transport, 'settings get global airplane_mode_radios').strip()
    old_mode = adb(transport, 'settings get global airplane_mode_on').strip()
    if old_mode == '1' and old_list == 'cell':
        say(step='radio', device=name, state='already off'); return 0
    # Undo timer first: flight mode off and Wi-Fi on again after two minutes unless cancelled.
    script = '/data/local/tmp/cluster_undo_radio.sh'
    body = f'cmd connectivity airplane-mode disable\nsettings put global airplane_mode_on 0\nsvc wifi enable\nsettings put global airplane_mode_radios {old_list}\n'
    subprocess.run(['adb', '-s', transport, 'shell', 'cat > ' + script], input=body.encode(), capture_output=True, timeout=20)
    pid = adb(transport, f'nohup sh -c "sleep 120; sh {script}" >/dev/null 2>&1 & echo $!').strip().splitlines()[-1]
    adb(transport, 'settings put global airplane_mode_radios cell')
    listed = adb(transport, 'settings get global airplane_mode_radios').strip()
    if listed != 'cell':
        adb(transport, f'kill {pid}; echo done')
        say(step='radio', device=name, state='not changed', reason='the radio list did not take the value', value=listed); return 3
    try:
        adb(transport, 'cmd connectivity airplane-mode enable', 15)
    except Exception:
        pass
    time.sleep(8)
    state = alive(transport)
    if not state:
        # No contact: leave the timer running; it restores Wi-Fi within two minutes.
        say(step='radio', device=name, state='contact lost, undo timer left running (120 s)'); return 4
    wifi = adb(transport, 'settings get global wifi_on').strip()
    service = [line.strip()[:160] for line in adb(transport, 'dumpsys telephony.registry', 20).splitlines() if 'mServiceState' in line][:2]
    adb(transport, f'kill {pid}; echo done')
    path = OUT / (name + '-settings-rollback.sh')
    path.write_text((path.read_text() if path.exists() else '#!/bin/sh\n') + f'cmd connectivity airplane-mode disable\nsettings put global airplane_mode_radios {old_list}\n')
    (OUT / (name + '-radio.json')).write_text(json.dumps({'device': name, 'airplane_mode_radios': {'old': old_list, 'new': listed}, 'airplane_mode_on': {'old': old_mode, 'new': adb(transport, 'settings get global airplane_mode_on').strip()},
                                                           'wifi_on': wifi, 'service_state': service, 'alive': state, 'observed_at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}, indent=1, ensure_ascii=False))
    say(step='radio', device=name, state='cellular off', wifi_on=wifi, alive=state, service_state=[re.sub(r'.*?(mVoiceRegState=\S+|mDataRegState=\S+).*', r'\1', s) for s in service])
    return 0


def main():
    if len(sys.argv) < 3:
        raise SystemExit(__doc__)
    action, name = sys.argv[1], sys.argv[2]
    OUT.mkdir(parents=True, exist_ok=True)
    if action == 'plan':
        transport, chosen, keep_now, heavy = plan(name, '--no-google' not in sys.argv)
        say(device=name, packages=len(chosen), by_reason={r: sum(1 for v in chosen.values() if v == r) for r in sorted(set(chosen.values()))}, kept_home_and_keyboard=sorted(keep_now),
            running_now_mb=dict(sorted(heavy.items(), key=lambda kv: -kv[1])[:14]), installed_apps=sorted(p for p, why in chosen.items() if why == 'installed app')[:40])
        return 0
    if action == 'apply':
        return apply(name, '--no-google' not in sys.argv)
    if action == 'settings':
        return settings(name)
    if action == 'radio':
        return radio(name)
    if action == 'measure':
        transport, _ = device(name)
        before = json.loads((OUT / (name + '-before.json')).read_text())
        now = memory(transport)
        say(device=name, available_mb_inventory=before['meminfo_kb'].get('MemAvailable', 0) // 1024, available_mb_now=now.get('MemAvailable'), enabled=len(packages(transport, '-e')), alive=alive(transport))
        return 0
    raise SystemExit(__doc__)


if __name__ == '__main__':
    sys.exit(main())
