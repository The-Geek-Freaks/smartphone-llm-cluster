"""Read-only inventory of every phone before any debloat or tweak. Writes one JSON per phone.

Usage: python3 -B fleet_inventory.py OUTDIR [DEVICE ...]
"""
import json, re, subprocess, sys, time
from pathlib import Path

ROOT = Path.home() / '.local/share/phone-cluster'
REG = json.loads((ROOT / 'state/registry.json').read_text())
OUT = Path(sys.argv[1]); OUT.mkdir(parents=True, exist_ok=True)
ONLY = set(sys.argv[2:])


def adb(transport, command, timeout=25):
    try:
        r = subprocess.run(['adb', '-s', transport, 'shell', command], capture_output=True, timeout=timeout)
        return r.stdout.decode('utf8', 'replace').replace('\r', '')
    except Exception as exc:
        return 'ERROR:' + type(exc).__name__


def packages(transport, flags):
    return sorted(line[8:].strip() for line in adb(transport, 'pm list packages ' + flags).splitlines() if line.startswith('package:'))


SETTINGS = [('global', 'mobile_data'), ('global', 'airplane_mode_on'), ('global', 'airplane_mode_radios'), ('global', 'airplane_mode_toggleable_radios'), ('global', 'wifi_on'),
            ('global', 'wifi_scan_always_enabled'), ('global', 'ble_scan_always_enabled'), ('secure', 'location_mode'), ('global', 'low_power'), ('global', 'bluetooth_on'),
            ('global', 'settings_enable_monitor_phantom_procs'), ('global', 'cached_apps_freezer'), ('global', 'always_finish_activities'), ('global', 'app_standby_enabled'),
            ('global', 'adaptive_battery_management_enabled'), ('global', 'wifi_sleep_policy'), ('global', 'stay_on_while_plugged_in'), ('global', 'auto_time')]
CONFIG = [('activity_manager', 'max_cached_processes'), ('activity_manager', 'max_phantom_processes')]

for name, transport in sorted(REG.items()):
    if not isinstance(transport, str) or ':' not in transport or (ONLY and name not in ONLY):
        continue
    began = time.time()
    info = {'device': name, 'observed_at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}
    props = adb(transport, 'getprop ro.product.model; getprop ro.product.manufacturer; getprop ro.build.version.release; getprop ro.build.version.sdk; getprop ro.product.cpu.abi; getprop gsm.sim.state; getprop gsm.operator.alpha; getprop gsm.network.type')
    if props.startswith('ERROR'):
        info['error'] = props
        (OUT / (name + '-before.json')).write_text(json.dumps(info, indent=1))
        print(name, 'unreachable'); continue
    keys = ('model', 'manufacturer', 'android', 'sdk', 'abi', 'sim_state', 'operator', 'network_type')
    info.update(dict(zip(keys, [x.strip() for x in props.splitlines()] + [''] * 8)))
    mem = adb(transport, 'cat /proc/meminfo')
    info['meminfo_kb'] = {k: int(v) for k, v in re.findall(r'(?m)^(MemTotal|MemFree|MemAvailable|Cached|SwapTotal|SwapFree|Zram|Active|Inactive):\s+(\d+) kB', mem)}
    info['enabled'] = packages(transport, '-e')
    info['disabled'] = packages(transport, '-d')
    info['third_party'] = packages(transport, '-3')
    info['system'] = packages(transport, '-s')
    info['settings'] = {ns + '/' + key: adb(transport, f'settings get {ns} {key}', 8).strip() for ns, key in SETTINGS}
    info['device_config'] = {ns + '/' + key: adb(transport, f'device_config get {ns} {key}', 8).strip() for ns, key in CONFIG}
    info['process_count'] = len(adb(transport, 'ps -A -o PID').splitlines()) - 1
    # Largest memory users (PSS): the debloat targets and the yardstick afterwards.
    pss = adb(transport, 'dumpsys -t 40 meminfo', 60)
    block = pss.split('Total PSS by process:', 1)[1].split('Total PSS by OOM adjustment:', 1)[0] if 'Total PSS by process:' in pss else (pss.split('Total RSS by process:', 1)[1].split('Total RSS by OOM adjustment:', 1)[0] if 'Total RSS by process:' in pss else '')
    top = []
    for line in block.splitlines():
        m = re.match(r'\s*([\d,.]+)K: (\S+) \(pid (\d+)', line)
        if m:
            top.append((int(re.sub(r'[,.]', '', m.group(1))), m.group(2)))
    info['top_memory_kb'] = [{'kb': kb, 'process': proc} for kb, proc in top[:45]]
    for key in ('Total RAM', 'Free RAM', 'Used RAM', 'Lost RAM', 'ZRAM', 'Tuning'):
        m = re.search(r'(?m)^\s*' + key + r':\s*(.+)$', pss)
        if m: info.setdefault('meminfo_summary', {})[key] = m.group(1).strip()[:160]
    info['cpu'] = {'governor': adb(transport, 'cat /sys/devices/system/cpu/cpu*/cpufreq/scaling_governor 2>&1', 8).split(),
                   'cur_khz': adb(transport, 'cat /sys/devices/system/cpu/cpu*/cpufreq/scaling_cur_freq 2>&1', 8).split(),
                   'max_khz': adb(transport, 'cat /sys/devices/system/cpu/cpu*/cpufreq/scaling_max_freq 2>&1', 8).split(),
                   'hw_max_khz': adb(transport, 'cat /sys/devices/system/cpu/cpu*/cpufreq/cpuinfo_max_freq 2>&1', 8).split(),
                   'online': adb(transport, 'cat /sys/devices/system/cpu/online', 8).strip()}
    info['distai_processes'] = [line.split() for line in adb(transport, 'ps -A -o PID,PPID,USER,PCY,NI,PRI,RSS,NAME').splitlines() if re.search(r'distai|llamaserver|rpcserver|tailscale|herd', line)]
    info['telephony'] = [line.strip()[:220] for line in adb(transport, 'dumpsys telephony.registry', 20).splitlines() if 'mServiceState' in line or 'mDataConnectionState' in line][:4]
    info['thermal'] = [line.strip() for line in adb(transport, 'dumpsys thermalservice', 15).splitlines() if 'Thermal Status' in line or 'mStatus' in line][:2]
    info['storage'] = [line for line in adb(transport, 'df -h /data /sdcard 2>/dev/null').splitlines()[:3]]
    info['seconds'] = round(time.time() - began, 1)
    (OUT / (name + '-before.json')).write_text(json.dumps(info, indent=1, ensure_ascii=False))
    m = info['meminfo_kb']
    print(json.dumps({'device': name, 'model': info['manufacturer'] + ' ' + info['model'], 'android': info['android'], 'sdk': info['sdk'],
                      'avail_mb': m.get('MemAvailable', 0) // 1024, 'total_mb': m.get('MemTotal', 0) // 1024, 'enabled': len(info['enabled']), 'disabled': len(info['disabled']), 'third_party': len(info['third_party']),
                      'processes': info['process_count'], 'sim': info['sim_state'], 'operator': info['operator'], 'airplane': info['settings']['global/airplane_mode_on'],
                      'governor': sorted(set(info['cpu']['governor']))[:3], 'top': [f"{t['process']}={t['kb'] // 1024}M" for t in info['top_memory_kb'][:8]], 'pcy': [' '.join(p[3:4] + p[-1:]) for p in info['distai_processes']][:6], 's': info['seconds']}, ensure_ascii=False))
