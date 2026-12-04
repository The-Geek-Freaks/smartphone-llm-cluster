"""Rootless multi-device ADB fleet CLI."""
import argparse
import json
import os
import re
import sys
from pathlib import Path
from adb import Adb, AdbError
from registry import Registry, valid_name

PACKAGE = re.compile(r'^[A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z][A-Za-z0-9_]*)+$')
PROTECTED = {'com.herd.phoneagent', 'com.android.shell', 'com.android.settings', 'com.android.systemui', 'com.google.android.gms', 'com.android.vending', 'com.distai.app'}
PROTECTED_NAMES = re.compile(r'(?:^|[._])(?:vpn|wireguard|tailscale|zerotier|openvpn|network|wifi|bluetooth|launcher|keyboard|inputmethod|deviceadmin|devicepolicy|mdm|management|remote|teamviewer|anydesk)(?:[._]|$)', re.I)
ACTORS = ['codex', 'jarvis', 'claude-desktop', 'pricebot']

def parser():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--registry', default=os.environ.get('PHONE_FLEET_REGISTRY', str(Path.home() / '.phone-fleet' / 'registry.json')))
    p.add_argument('--adb', default=os.environ.get('ADB', 'adb'))
    p.add_argument('--timeout', type=float, default=30)
    p.add_argument('--actor', default='codex', help='Journal label only; not authentication')
    p.add_argument('--lease-token', default=os.environ.get('PHONE_FLEET_LEASE_TOKEN'))
    s = p.add_subparsers(dest='command', required=True)
    s.add_parser('discover'); s.add_parser('slots')
    a=s.add_parser('claim'); a.add_argument('name'); a.add_argument('--ttl', type=int, default=600)
    a=s.add_parser('release'); a.add_argument('name')
    a=s.add_parser('add'); a.add_argument('name')
    for command in ('enroll', 'rebind'):
        a=s.add_parser(command); a.add_argument('name'); a.add_argument('serial')
    for cmd in ('status', 'apps', 'screen-on', 'screen-off', 'sensor-list'):
        a=s.add_parser(cmd); a.add_argument('name')
    a=s.add_parser('sensor-sample'); a.add_argument('name'); a.add_argument('sensor_type', type=int); a.add_argument('duration_ms', type=int)
    for cmd in ('screenshot', 'ui'):
        a=s.add_parser(cmd); a.add_argument('name'); a.add_argument('output')
    a=s.add_parser('tap'); a.add_argument('name'); a.add_argument('x', type=int); a.add_argument('y', type=int)
    a=s.add_parser('swipe'); a.add_argument('name'); [a.add_argument(x, type=int) for x in ('x1','y1','x2','y2','duration_ms')]
    a=s.add_parser('keyevent'); a.add_argument('name'); a.add_argument('key')
    a=s.add_parser('text'); a.add_argument('name'); a.add_argument('text')
    for cmd in ('control-home', 'control-back'):
        a=s.add_parser(cmd); a.add_argument('name')
    a=s.add_parser('control-screenshot'); a.add_argument('name'); a.add_argument('output')
    a=s.add_parser('control-tap'); a.add_argument('name'); a.add_argument('x', type=int); a.add_argument('y', type=int)
    a=s.add_parser('control-swipe'); a.add_argument('name'); [a.add_argument(x, type=int) for x in ('x1','y1','x2','y2','duration_ms')]
    a=s.add_parser('control-text'); a.add_argument('name'); a.add_argument('text')
    a=s.add_parser('install'); a.add_argument('name'); a.add_argument('apk'); a.add_argument('--replace', action='store_true')
    a=s.add_parser('force-stop'); a.add_argument('name'); a.add_argument('package')
    a=s.add_parser('logcat'); a.add_argument('name'); a.add_argument('--lines', type=int, default=200)
    a=s.add_parser('shell'); a.add_argument('name'); a.add_argument('argv', nargs=argparse.REMAINDER)
    return p

def show(data):
    if isinstance(data, bytes): sys.stdout.write(data.decode('utf-8', 'replace'))
    else: print(json.dumps(data, indent=2, ensure_ascii=False))

def main(argv=None):
    args=parser().parse_args(argv)
    try:
        if args.timeout <= 0: raise ValueError('Timeout must be positive')
        valid_name(args.actor)
        reg=Registry(args.registry); adb=Adb(args.adb, args.timeout)
        if args.command == 'slots': show(reg.read()); return 0
        if args.command == 'discover':
            devices=adb.devices(); known=reg.read()
            show([dict(item, slot=next((n for n,s in known.items() if s == item['serial']), None)) for item in devices]); return 0
        if args.command == 'add':
            reg.update(args.name, None, create_only=True); show({'slot':args.name, 'serial':None}); return 0
        if args.command in ('enroll','rebind'):
            if args.name not in reg.read(): raise ValueError('Unknown slot; add it first')
            if not any(d['serial'] == args.serial and d['state'] == 'device' for d in adb.devices()): raise ValueError('Transport is not an authenticated online ADB device')
            identity=physical_identity(adb,args.serial)
            with reg.device_lock(identity['serial']):
                if args.command == 'rebind': reg.require_lease(identity['serial'],args.actor,args.lease_token)
                reg.bind(args.name,args.serial,identity,rebind=args.command == 'rebind')
            show({'slot':args.name, 'transport':args.serial, 'identity':identity}); return 0
        valid_name(args.name)
        serial=reg.read().get(args.name)
        if serial is None: raise ValueError('Unknown or pending device slot')
        identity=reg.device_identity(args.name)
        lock_key=identity['serial']
        with reg.device_lock(lock_key):
            if reg.read().get(args.name) != serial: raise ValueError('Device enrollment changed; retry')
            if args.command == 'claim':
                result=reg.claim(lock_key,args.actor,args.ttl); show(result); return 0
            if args.command == 'release':
                reg.release(lock_key,args.actor,args.lease_token); show({'result':'released'}); return 0
            reg.require_lease(lock_key,args.actor,args.lease_token)
            if physical_identity(adb,serial) != identity: raise ValueError('Connected transport physical identity does not match enrolled device')
            try:
                result=execute(args, adb, serial)
            except Exception:
                try: reg.journal(args.actor,args.name,args.command,'failed')
                except OSError as e: print(f'Warning: journal write failed: {e}',file=sys.stderr)
                raise
            try: reg.journal(args.actor,args.name,args.command,'accepted')
            except OSError as e: print(f'Warning: action completed but journal write failed: {e}',file=sys.stderr)
        if result is not None: show(result)
        return 0
    except (ValueError, OSError, AdbError, json.JSONDecodeError) as e:
        print(f'Error: {e}', file=sys.stderr); return 1

def physical_identity(adb, transport):
    serial=adb.shell(transport,['getprop','ro.serialno']).decode('utf-8','replace').strip()
    if not serial or serial.lower() in ('unknown','null','none'):
        serial=adb.shell(transport,['getprop','ro.boot.serialno']).decode('utf-8','replace').strip()
    model=adb.shell(transport,['getprop','ro.product.model']).decode('utf-8','replace').strip()
    if not serial or serial.lower() in ('unknown','null','none') or not model or model.lower() in ('unknown','null','none'):
        raise ValueError('Cannot establish physical serial and model through ADB; refusing enrollment')
    if len(serial)>256 or len(model)>256 or any(ord(x)<32 for x in serial+model): raise ValueError('Invalid physical identity')
    return {'serial':serial,'model':model}

def validate_png(data):
    import struct, zlib
    if not data.startswith(b'\x89PNG\r\n\x1a\n'): raise ValueError('Device did not return a PNG')
    offset=8; first=True; image_data=False
    while offset + 12 <= len(data):
        size=struct.unpack_from('>I',data,offset)[0]
        end=offset+12+size
        if end > len(data): break
        kind=data[offset+4:offset+8]; payload=data[offset+8:offset+8+size]
        crc=struct.unpack_from('>I',data,offset+8+size)[0]
        if zlib.crc32(kind+payload) & 0xffffffff != crc: raise ValueError('PNG checksum mismatch')
        if first:
            if kind != b'IHDR' or size != 13 or not all(struct.unpack_from('>II',payload)): raise ValueError('Invalid PNG dimensions or IHDR')
            first=False
        if kind == b'IDAT': image_data=True
        if kind == b'IEND':
            if size != 0 or end != len(data) or not image_data: break
            return
        offset=end
    raise ValueError('Incomplete PNG')

def accessibility_control(a, adb, serial):
    import time, uuid
    action = a.command.removeprefix('control-')
    if action not in ('tap','swipe','text','home','back','screenshot'): raise ValueError('Unsupported control action')
    tokens=['am','startservice','-n','com.herd.phoneagent/.ControlCommandService']
    if action == 'tap':
        if a.x < 0 or a.y < 0: raise ValueError('Coordinates must be nonnegative')
        tokens += ['--ei','x',a.x,'--ei','y',a.y]
    elif action == 'swipe':
        if min(a.x1,a.y1,a.x2,a.y2)<0 or not 1<=a.duration_ms<=10000: raise ValueError('Invalid coordinates or duration')
        tokens += ['--ei','x',a.x1,'--ei','y',a.y1,'--ei','x2',a.x2,'--ei','y2',a.y2,'--ei','duration_ms',a.duration_ms]
    elif action == 'text':
        if len(a.text.encode('utf-16-le'))//2 > 4096: raise ValueError('Text exceeds 4096 UTF-16 code units')
        tokens += ['--es','text',a.text]
    request=uuid.uuid4().hex
    tokens += ['--es','control_action',action,'--es','request_id',request]
    deadline=time.monotonic()+10; original_timeout=adb.timeout
    try:
        adb.timeout=min(original_timeout,max(.01,deadline-time.monotonic()))
        try: response=adb.shell(serial,tokens).decode('utf-8','replace')
        except AdbError: raise AdbError('Control service launch failed') from None
        if 'Error:' in response or 'Exception' in response: raise AdbError('Control service launch failed')
        while time.monotonic()<deadline:
            adb.timeout=min(original_timeout,max(.01,deadline-time.monotonic()))
            try: raw=adb.run(['exec-out','run-as','com.herd.phoneagent','cat',f'files/herd/control/{request}.json'],serial)
            except AdbError:
                time.sleep(min(.2,max(0,deadline-time.monotonic()))); continue
            try: result=json.loads(raw)
            except (ValueError,UnicodeDecodeError):
                time.sleep(min(.2,max(0,deadline-time.monotonic()))); continue
            if not isinstance(result,dict) or result.get('request_id') != request or result.get('action') != action:
                time.sleep(min(.2,max(0,deadline-time.monotonic()))); continue
            if result.get('status') == 'error':
                code=result.get('error_code'); code=code if isinstance(code,str) and re.fullmatch(r'[a-z0-9_]{1,80}',code) else 'unknown'
                raise AdbError('Control service error: '+code)
            if result.get('status') == 'ok':
                if action == 'screenshot':
                    if result.get('image_file') != f'control/{request}.png': raise AdbError('Control screenshot path mismatch')
                    adb.timeout=min(original_timeout,max(.01,deadline-time.monotonic()))
                    data=adb.run(['exec-out','run-as','com.herd.phoneagent','cat',f'files/herd/control/{request}.png'],serial)
                    validate_png(data); Path(a.output).write_bytes(data)
                    return {'saved':str(Path(a.output)), 'bytes':len(data), 'request_id':request}
                return {'result':'Accessibility action completed; resulting UI state not verified','request_id':request}
            time.sleep(min(.2,max(0,deadline-time.monotonic())))
        raise AdbError('Control service did not return a matching terminal result within 10 seconds')
    finally: adb.timeout=original_timeout

def execute(a, adb, serial):
    cmd=a.command
    if cmd.startswith("control-"): return accessibility_control(a, adb, serial)
    if cmd == 'status':
        queries={'model':['getprop','ro.product.model'], 'sdk':['getprop','ro.build.version.sdk'], 'abi':['getprop','ro.product.cpu.abi'], 'ram':['cat','/proc/meminfo'], 'storage':['df','-h','/data'], 'battery':['dumpsys','battery'], 'thermal':['dumpsys','thermalservice']}
        result={}
        for key, query in queries.items():
            try:
                value=adb.shell(serial, query).decode('utf-8','replace').strip()
                if not value: raise AdbError('empty response')
                result[key]={'value':value}
            except AdbError as e:
                result[key]={'error':str(e)}
        if any('error' in result[key] for key in ('model','sdk','abi','ram')):
            print(json.dumps(result,indent=2),file=sys.stderr); raise AdbError('Required status inspection failed')
        return result
    if cmd == 'screenshot':
        data=adb.run(['exec-out','screencap','-p'], serial)
        validate_png(data)
        Path(a.output).write_bytes(data); return {'saved':str(Path(a.output)), 'bytes':len(data)}
    if cmd == 'ui':
        import uuid
        remote='/sdcard/phone-fleet-'+uuid.uuid4().hex+'.xml'
        try:
            adb.shell(serial,['uiautomator','dump',remote])
            data=adb.run(['exec-out','cat',remote],serial)
        finally:
            try: adb.shell(serial,['rm','-f',remote])
            except (AdbError, OSError) as e: print(f'Warning: UI temporary file cleanup failed for {remote}: {e}', file=sys.stderr)
        if b'<hierarchy' not in data: raise ValueError('Device did not return a UI hierarchy')
        Path(a.output).write_bytes(data); return {'saved':str(Path(a.output)), 'bytes':len(data)}
    if cmd == 'apps': return adb.shell(serial,['pm','list','packages','-3'])
    if cmd in ('sensor-list', 'sensor-sample'):
        import time, uuid
        request_id=uuid.uuid4().hex
        action='list_sensors' if cmd == 'sensor-list' else 'sample_sensor'
        tokens=['am','start','-n','com.herd.phoneagent/.MainActivity','--es','herd_action',action,'--es','request_id',request_id]
        if cmd == 'sensor-sample':
            if a.sensor_type <= 0 or not 1 <= a.duration_ms <= 10000: raise ValueError('sensor_type must be positive and duration_ms must be 1..10000')
            tokens += ['--ei','sensor_type',a.sensor_type,'--ei','duration_ms',a.duration_ms]
        deadline=time.monotonic()+15
        original_timeout=adb.timeout
        try:
            adb.timeout=min(original_timeout, max(.01,deadline-time.monotonic()))
            output=adb.shell(serial,tokens).decode('utf-8','replace')
            if 'Error:' in output or 'Exception' in output: raise AdbError('Sensor agent launch failed: '+output.strip())
            while time.monotonic() < deadline:
                adb.timeout=min(original_timeout, max(.01,deadline-time.monotonic()))
                try:
                    try:
                        raw=adb.run(['exec-out','run-as','com.herd.phoneagent','cat',f'files/herd/{request_id}.json'],serial)
                    except AdbError:
                        time.sleep(min(.2,max(0,deadline-time.monotonic()))); continue
                    result=json.loads(raw)
                    if result.get('request_id') == request_id and result.get('action') == action:
                        if result.get('status') == 'ok': return result
                        if result.get('status') == 'error': raise AdbError('Sensor agent error: '+str(result.get('error_code'))+' '+str(result.get('message')))
                except (json.JSONDecodeError, UnicodeDecodeError): pass
                time.sleep(min(.2,max(0,deadline-time.monotonic())))
            raise AdbError('Sensor agent did not return a matching terminal result within 15 seconds')
        finally: adb.timeout=original_timeout
    if cmd == 'logcat':
        if not 1 <= a.lines <= 10000: raise ValueError('Lines must be between 1 and 10000')
        return adb.run(['logcat','-d','-t',str(a.lines)],serial)
    if cmd == 'install':
        path=Path(a.apk).expanduser().resolve()
        if not path.is_file() or path.suffix.lower() != '.apk': raise ValueError('APK must be an existing .apk file')
        out=adb.run(['install'] + (['-r'] if a.replace else []) + [str(path)],serial)
        if b'Success' not in out: raise AdbError('Install did not report Success: '+out.decode('utf-8','replace'))
        return {'result':'ADB reported Success; application behavior has not been verified'}
    if cmd == 'force-stop':
        if not PACKAGE.fullmatch(a.package): raise ValueError('Invalid package name')
        if a.package.lower() in PROTECTED or PROTECTED_NAMES.search(a.package) or a.package.lower().startswith(('android.', 'com.android.', 'com.herd.')): raise ValueError('Protected system or control package; use explicit shell for advanced work')
        def query(*args): return adb.shell(serial,list(args)).decode('utf-8','replace').strip()
        def packages(output): return {x.removeprefix('package:').strip() for x in output.splitlines() if x.startswith('package:')}
        third=packages(query('pm','list','packages','-3','--user','0'))
        system=packages(query('pm','list','packages','-s','--user','0'))
        if a.package not in third or a.package in system: raise ValueError('Not a confirmed third-party package for user 0')
        launcher=query('cmd','package','resolve-activity','--brief','-a','android.intent.action.MAIN','-c','android.intent.category.HOME')
        ime=query('settings','get','secure','default_input_method')
        homes=re.findall(r'(?m)^\s*([A-Za-z][A-Za-z0-9_.]*)/[A-Za-z0-9_.$]+\s*$',launcher)
        keyboard=re.fullmatch(r'([A-Za-z][A-Za-z0-9_.]*)/[A-Za-z0-9_.$]+',ime)
        if not homes or not keyboard: raise ValueError('Cannot establish launcher and input method')
        if a.package in homes or a.package == keyboard.group(1): raise ValueError('Current launcher or input method is protected')
        tokens=['am','force-stop','--user','0',a.package]
    elif cmd == 'tap': tokens=['input','tap',a.x,a.y]
    elif cmd == 'swipe': tokens=['input','swipe',a.x1,a.y1,a.x2,a.y2,a.duration_ms]
    elif cmd == 'keyevent': tokens=['input','keyevent',a.key]
    elif cmd == 'text': tokens=['input','text',a.text.replace(' ','%s')]
    elif cmd == 'screen-on': tokens=['input','keyevent','KEYCODE_WAKEUP']
    elif cmd == 'screen-off': tokens=['input','keyevent','KEYCODE_SLEEP']
    elif cmd == 'shell':
        tokens=a.argv
        if tokens and tokens[0] == '--': tokens=tokens[1:]
        if not tokens: raise ValueError('Provide shell argv after --')
        return adb.shell(serial,tokens)
    else: raise ValueError('Unknown command')
    adb.shell(serial,tokens)
    return {'result':'ADB command accepted; resulting device state not verified'}

if __name__ == '__main__': sys.exit(main())




