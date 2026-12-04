"""Bounded rediscovery of already enrolled wireless ADB identities."""
import argparse
import contextlib
import hashlib
import json
import math
import os
import re
import sys
import time
import xml.etree.ElementTree as ET
import uuid
from datetime import datetime, timezone
from pathlib import Path

p = argparse.ArgumentParser()
p.add_argument('--fleet-dir', default=str(Path.home()/'.local/share/phone-cluster/fleet'))
p.add_argument('--registry', default=str(Path.home()/'.local/share/phone-cluster/state/registry.json'))
p.add_argument('--adb', default='adb')
p.add_argument('--once', action='store_true', required=True)
p.add_argument('--deadline', type=float, default=22)
args = None


def network_endpoint(value):
    if not isinstance(value, str): return False
    match = re.fullmatch(r'(?:[A-Za-z0-9._-]+|\[[0-9A-Fa-f:]+\]):([0-9]{1,5})', value)
    return bool(match and 1 <= int(match.group(1)) <= 65535)

def recovery_policy(path, identity):
    try: data=json.loads(Path(path).read_text(encoding='utf8'))
    except (OSError,ValueError): return False
    devices=data.get('devices') if isinstance(data,dict) else None
    row=devices.get(identity.get('serial')) if isinstance(devices,dict) else None
    return isinstance(row,dict) and row.get('model')==identity.get('model') and row.get('worker_recovery') is True

def control_policy(path, identity):
    try: data=json.loads(Path(path).read_text(encoding='utf8'))
    except (OSError,ValueError): return False
    devices=data.get('devices') if isinstance(data,dict) else None
    row=devices.get(identity.get('serial')) if isinstance(devices,dict) else None
    return isinstance(row,dict) and row.get('model')==identity.get('model') and row.get('control_recovery') is True

def stopped_control(path):
    try: data=json.loads(Path(path).read_text(encoding='utf8'))
    except (OSError,ValueError): return False
    return isinstance(data,dict) and data.get('version')==1 and data.get('state') in ('stopped','unconfigured') and data.get('actor') is None and data.get('ids')==[]

def control_allows_target(path,slot,serial):
    if stopped_control(path): return True
    try: data=json.loads(Path(path).read_text(encoding='utf8'))
    except (OSError,ValueError): return False
    if not isinstance(data,dict) or data.get('version')!=1 or data.get('state')!='active' or not isinstance(data.get('actor'),str) or not data['actor'] or not isinstance(data.get('instance_id'),str) or not data['instance_id'] or data.get('error') is not None: return False
    ids=data.get('ids'); plan=data.get('plan'); bindings=data.get('bindings')
    if not isinstance(ids,list) or not ids or any(not isinstance(x,str) or not x for x in ids) or len(set(ids))!=len(ids) or slot in ids: return False
    if not isinstance(plan,dict) or not isinstance(bindings,dict) or set(bindings)!=set(ids) or plan.get('_bindings')!=bindings: return False
    assignments=plan.get('assignments')
    if not isinstance(assignments,list) or len(assignments)!=len(ids) or any(not isinstance(a,dict) or not isinstance(a.get('device_id'),str) for a in assignments): return False
    names=[a['device_id'] for a in assignments]
    if len(set(names))!=len(names) or set(names)!=set(ids): return False
    head=plan.get('coordinator_device_id')
    if head not in ids or any(a.get('role')!=('coordinator' if a['device_id']==head else 'worker') for a in assignments): return False
    seen=set()
    for value in bindings.values():
        if not isinstance(value,dict) or any(not isinstance(value.get(key),str) or not value[key] for key in ('serial','model','transport')): return False
        if value['serial']==serial or value['serial'] in seen: return False
        seen.add(value['serial'])
    return True

def display_off(text):
    panels=[line for line in (text or '').splitlines() if 'DisplayDeviceInfo{' in line and re.search(r'\btype (?:INTERNAL|BUILT_IN)\b',line)]
    if panels:
        states=[]
        for line in panels:
            found=re.findall(r'\b(?:state|committedState) ([A-Za-z0-9_]+)\b',line)
            if not found: return False
            states.extend(found)
        return bool(states) and all(value=='OFF' for value in states)
    values=re.findall(r'(?im)^\s*(?:mScreenState|Display State|state)\s*[=:]\s*([^\r\n]*)$',text or '')
    return bool(values) and all(value.strip()=='OFF' for value in values)

def worker_desired(xml):
    try:
        root=ET.fromstring(xml)
        if root.tag!='map': return False
        nodes=[x for x in root if x.tag=='boolean' and x.get('name')=='worker_desired']
        return len(nodes)==1 and nodes[0].get('value')=='true'
    except ET.ParseError: return False

def app_process_state(adb, transport, package='com.distai.app'):
    command=f'p="$(pidof {package})"; rc=$?; if [ "$rc" -eq 0 ] && [ -n "$p" ]; then echo PRESENT; elif [ "$rc" -eq 1 ] && [ -z "$p" ]; then echo ABSENT; else echo UNKNOWN; fi; exit 0'
    try: value=adb.shell(transport,['sh','-c',command]).decode('utf8','replace').strip()
    except Exception: return 'unknown'
    return {'PRESENT':'present','ABSENT':'absent'}.get(value,'unknown')

def package_not_force_stopped(text):
    rows=[line for line in (text or '').splitlines() if re.match(r'^\s*User 0:\s*',line,re.I) and re.search(r'\bstopped=(?:true|false)\b',line,re.I)]
    if len(rows)!=1: return False
    states=re.findall(r'\bstopped=(true|false)\b',rows[0],re.I)
    return states==['false']

def tailscale_launcher(text):
    value=(text or '').strip()
    return value if re.fullmatch(r'com\.tailscale\.ipn/[A-Za-z0-9_.$]+',value) else None

def save_recovery_state(reg, state):
    reg._atomic_json(reg.root/'reconnect-worker-recovery.json',{'version':1,'devices':state})

def physical_matches(adb,transport,identity):
    serial=adb.shell(transport,['getprop','ro.serialno']).decode('utf8','replace').strip()
    if not serial or serial.lower() in ('unknown','null','none'):
        serial=adb.shell(transport,['getprop','ro.boot.serialno']).decode('utf8','replace').strip()
    model=adb.shell(transport,['getprop','ro.product.model']).decode('utf8','replace').strip()
    return serial==identity.get('serial') and model==identity.get('model')

def recover_worker(reg, adb, identity, transport, lock, old, item, end, recovery_state=None, iteration=None, already_locked=False):
    if not recovery_policy(reg.root/'reconnect-worker-recovery-policy.json',identity): return
    recovery_state={} if recovery_state is None else recovery_state; iteration={} if iteration is None else iteration
    state=recovery_state.get(identity['serial'],{}) if isinstance(recovery_state,dict) else {}
    now=time.time()
    if iteration.get('attempted'): item['worker_recovery']={'outcome':'iteration_limit'}; return
    if not control_allows_target(reg.root/'dashboard-cluster-control.json',item['_slot'],identity['serial']): item['worker_recovery']={'outcome':'controller_active'}; return
    serial=identity['serial']; actor='reconnect-worker-recovery'; token=None; launched=False
    try:
        guard=contextlib.nullcontext() if already_locked else lock(reg.root/'locks'/(hashlib.sha256(serial.encode()).hexdigest()+'.lock'),timeout=.1)
        with guard:
            if reg.read().get(item['_slot'])!=transport or reg.device_identity(item['_slot'])!=identity or reg.lease(serial): item['worker_recovery']={'outcome':'leased_or_changed'}; return
            desired=adb.shell(transport,['run-as','com.distai.app','cat','shared_prefs/distai.xml']).decode('utf8','replace')
            if not worker_desired(desired): item['worker_recovery']={'outcome':'not_desired'}; return
            process=app_process_state(adb,transport)
            if process=='present':
                recovery_state[serial]={k:v for k,v in state.items() if k not in ('attempts','next_after')}; save_recovery_state(reg,recovery_state)
                item['worker_recovery']={'outcome':'process_seen'}; return
            if process!='absent': item['worker_recovery']={'outcome':'process_'+process}; return
            if isinstance(state,dict) and state.get('next_after',0)>now: item['worker_recovery']={'outcome':'backoff','attempts':state.get('attempts',0),'next_after':state['next_after']}; return
            package=adb.shell(transport,['dumpsys','package','com.distai.app']).decode('utf8','replace')
            if not package_not_force_stopped(package): item['worker_recovery']={'outcome':'package_stopped_or_unknown'}; return
            power=adb.shell(transport,['dumpsys','display']).decode('utf8','replace')
            if not display_off(power): item['worker_recovery']={'outcome':'display_not_off'}; return
            if time.monotonic()+2>=end: item['worker_recovery']={'outcome':'budget'}; return
            lease=reg.claim(serial,actor,60); token=lease['token']; reg.require_lease(serial,actor,token)
            attempts=(state.get('attempts',0) if isinstance(state,dict) else 0)+1
            record=dict(state,attempts=attempts,next_after=now+(3600 if attempts>=3 else 60*attempts))
            recovery_state[serial]=record; save_recovery_state(reg,recovery_state); iteration['attempted']=True
            if reg.read().get(item['_slot'])!=transport or reg.device_identity(item['_slot'])!=identity or not physical_matches(adb,transport,identity): item['worker_recovery']={'outcome':'leased_or_changed'}; return
            reg.require_lease(serial,actor,token)
            if not control_allows_target(reg.root/'dashboard-cluster-control.json',item['_slot'],identity['serial']): item['worker_recovery']={'outcome':'controller_active'}; return
            launched=True
            adb.shell(transport,['am','start-foreground-service','--user','0','-n','com.distai.app/.NodeService','-a','worker_restore'])
            item['worker_recovery']=dict(record,outcome='attempted_not_confirmed')
    except Exception:
        item['worker_recovery']=dict(recovery_state.get(serial,{}),outcome='failed')
    finally:
        if token:
            try: reg.release(serial,actor,token)
            except Exception: item['worker_recovery']=dict(item.get('worker_recovery',{}),outcome='release_failed')

def guard_desired(xml):
    try:
        root=ET.fromstring(xml)
        nodes=[x for x in root if x.get('name')=='enabled']
        return root.tag=='map' and len(nodes)==1 and nodes[0].tag=='boolean' and nodes[0].get('value')=='true'
    except ET.ParseError: return False

def tailscale_process_state(adb,transport):
    try:
        lines=adb.shell(transport,['ps','-A','-o','NAME']).decode('utf8','replace').splitlines()
        if not lines or lines[0].strip()!='NAME': return 'unknown'
        names=[line.strip() for line in lines[1:] if line.strip()]
        if any(not re.fullmatch(r'[A-Za-z0-9_.$:/-]+',name) for name in names): return 'unknown'
        return 'present' if any(name=='com.tailscale.ipn' or name.startswith('com.tailscale.ipn:') for name in names) else 'absent'
    except Exception: return 'unknown'

def boot_watch(reg,adb,identity,transport,item,previous):
    if not policy_flag(reg.root/'reconnect-worker-recovery-policy.json',identity,'boot_watch'): return
    try:
        boot=adb.shell(transport,['cat','/proc/sys/kernel/random/boot_id']).decode().strip()
        boot=str(uuid.UUID(boot))
        uptime=adb.shell(transport,['cat','/proc/uptime']).decode().split()[0]
        uptime=float(uptime)
        if not 0<=uptime<1e10: return
        reason=adb.shell(transport,['getprop','ro.boot.bootreason']).decode('utf8','replace').strip()
        if not re.fullmatch(r'[A-Za-z0-9_,.:-]{1,128}',reason): reason=None
        old=previous if isinstance(previous,dict) else {}
        history=old.get('changes',[]); history=history[-9:] if isinstance(history,list) else []
        if old.get('boot_id') and old['boot_id']!=boot:
            history.append({'previous_boot_id':old['boot_id'],'boot_id':boot,'observed_at':datetime.now(timezone.utc).isoformat(),'reason':reason})
        item['boot_watch']={'boot_id':boot,'uptime_seconds':uptime,'reason':reason,'changes':history}
    except (ValueError,TypeError,IndexError,OSError): pass
    except Exception: pass

def policy_flag(path, identity, flag):
    try: data=json.loads(Path(path).read_text(encoding='utf8'))
    except (OSError,ValueError): return False
    devices=data.get('devices') if isinstance(data,dict) else None
    row=devices.get(identity.get('serial')) if isinstance(devices,dict) else None
    return isinstance(row,dict) and row.get('model')==identity.get('model') and row.get(flag) is True

def update_control_presence(reg, recovery_state, serial, observations, now):
    state=recovery_state.get(serial)
    if not isinstance(state,dict): return
    updated=dict(state)
    for app in ('herd','tailscale'):
        since_key=app+'_present_since'; last_key=app+'_present_last'
        if not any(k in state for k in (app+'_attempts',app+'_next_after',since_key,last_key)): continue
        if observations.get(app)!='present' or type(now) not in (int,float) or not math.isfinite(now) or now<0:
            updated.pop(since_key,None); updated.pop(last_key,None); continue
        since=state.get(since_key); last=state.get(last_key)
        valid=all(type(x) in (int,float) and math.isfinite(x) for x in (since,last)) and 0<=since<=last<=now and now-last<=90
        if not valid: since=now
        updated[since_key]=since; updated[last_key]=now
        if now-since>=120:
            updated.pop(app+'_attempts',None); updated.pop(app+'_next_after',None)
            updated.pop(since_key,None); updated.pop(last_key,None)
    if updated!=state:
        recovery_state[serial]=updated; save_recovery_state(reg,recovery_state)

def observe_control_presence(reg,adb,identity,transport,slot,recovery_state,end):
    observations={}
    state=recovery_state.get(identity['serial'])
    if not isinstance(state,dict) or not any(k in state for app in ('herd','tailscale') for k in (app+'_attempts',app+'_next_after',app+'_present_since',app+'_present_last')): return
    try:
        if not control_policy(reg.root/'reconnect-worker-recovery-policy.json',identity) or not control_allows_target(reg.root/'dashboard-cluster-control.json',slot,identity['serial']) or reg.lease(identity['serial']): return
        if time.monotonic()+2>=end: return
        adb.timeout=min(2,max(.1,end-time.monotonic()-.1))
        if not display_off(adb.shell(transport,['dumpsys','display']).decode('utf8','replace')): return
        observations['herd']=app_process_state(adb,transport,'com.herd.phoneagent')
        if time.monotonic()+.2<end:
            adb.timeout=min(2,max(.1,end-time.monotonic()-.1))
            observations['tailscale']=tailscale_process_state(adb,transport)
    except Exception: pass
    finally:
        update_control_presence(reg,recovery_state,identity['serial'],observations,time.time())

def recover_controls(reg, adb, identity, transport, item, end, recovery_state, iteration):
    if not control_policy(reg.root/'reconnect-worker-recovery-policy.json',identity): return
    if iteration.get('attempted') or not control_allows_target(reg.root/'dashboard-cluster-control.json',item['_slot'],identity['serial']): return
    serial=identity['serial']; state=recovery_state.get(serial,{})
    if not isinstance(state,dict): return
    now=time.time(); token=None; launched_tail=False
    def shell(command):
        remaining=end-time.monotonic()
        if remaining<=.15: raise TimeoutError('iteration deadline')
        adb.timeout=min(2,remaining-.1)
        return adb.shell(transport,command)
    try:
        if reg.read().get(item['_slot'])!=transport or reg.device_identity(item['_slot'])!=identity or reg.lease(serial): item['control_recovery']={'outcome':'leased_or_changed'}; return
        power=shell(['dumpsys','display']).decode('utf8','replace')
        if not display_off(power): item['control_recovery']={'outcome':'display_not_off'}; return
        selected=None
        try: guard=shell(['run-as','com.herd.phoneagent','cat','shared_prefs/wifi_guard.xml']).decode('utf8','replace')
        except Exception: guard=''
        if guard_desired(guard) and app_process_state(adb,transport,'com.herd.phoneagent')=='absent' and package_not_force_stopped(shell(['dumpsys','package','com.herd.phoneagent']).decode('utf8','replace')) and state.get('herd_next_after',0)<=now:
            selected='herd'
        if selected is None:
            wanted=shell(['settings','get','secure','always_on_vpn_app']).decode('utf8','replace').strip()
            if wanted=='com.tailscale.ipn' and tailscale_process_state(adb,transport)=='absent' and package_not_force_stopped(shell(['dumpsys','package','com.tailscale.ipn']).decode('utf8','replace')) and state.get('tailscale_next_after',0)<=now:
                resolved=shell(['cmd','package','resolve-activity','--brief','-a','android.intent.action.MAIN','-c','android.intent.category.LAUNCHER','com.tailscale.ipn']).decode('utf8','replace').splitlines()
                component=tailscale_launcher(resolved[-1]) if resolved else None
                if component: selected='tailscale'
        if selected is None: item['control_recovery']={'outcome':'not_eligible_or_backoff'}; return
        if time.monotonic()+2>=end: item['control_recovery']={'outcome':'budget'}; return
        actor='reconnect-control-recovery'; lease=reg.claim(serial,actor,60); token=lease['token']; reg.require_lease(serial,actor,token)
        record=dict(state); count=record.get(selected+'_attempts',0)
        if type(count) is not int or count<0: count=0
        count+=1; record[selected+'_attempts']=count; record[selected+'_next_after']=now+(3600 if count>=3 else 60*count)
        recovery_state[serial]=record; save_recovery_state(reg,recovery_state); iteration['attempted']=True
        if reg.read().get(item['_slot'])!=transport or reg.device_identity(item['_slot'])!=identity or not physical_matches(adb,transport,identity): item['control_recovery']={'outcome':'leased_or_changed'}; return
        reg.require_lease(serial,actor,token)
        if not control_allows_target(reg.root/'dashboard-cluster-control.json',item['_slot'],identity['serial']): item['control_recovery']={'outcome':'controller_active'}; return
        if selected=='herd': shell(['am','start-foreground-service','--user','0','-n','com.herd.phoneagent/.WifiAdbGuard','-a','com.herd.phoneagent.guard.RESUME'])
        else:
            launched_tail=True
            shell(['am','start','--user','0','-n',component])
        item['control_recovery']={'outcome':selected+'_attempted_not_confirmed'}
    except Exception: item['control_recovery']={'outcome':'failed'}
    finally:
        if launched_tail:
            try: adb.shell(transport,['input','keyevent','KEYCODE_SLEEP'])
            except Exception: item['control_recovery']=dict(item.get('control_recovery',{}),sleep_restore_failed=True)
        if token:
            try: reg.release(serial,actor,token)
            except Exception: item['control_recovery']=dict(item.get('control_recovery',{}),release_failed=True)

def run_once(reg, adb, physical_identity, lock, deadline=22):
    end = time.monotonic() + deadline
    state_path = reg.root / 'reconnect-status.json'
    try:
        previous = json.loads(state_path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        previous = {}
    result = {'updated_at': datetime.now(timezone.utc).isoformat(), 'devices': {}}
    try: recovery_state=json.loads((reg.root/'reconnect-worker-recovery.json').read_text(encoding='utf8')).get('devices',{})
    except (OSError,ValueError,AttributeError): recovery_state={}
    if not isinstance(recovery_state,dict): recovery_state={}
    iteration={'attempted':False}
    def budget():
        left = end - time.monotonic()
        if left <= .15: raise TimeoutError('iteration deadline')
        adb.timeout = min(2, left - .1)
    def invoke(cmd):
        budget(); return adb.run(cmd).decode('utf-8', 'replace')
    def identity(transport):
        budget(); return physical_identity(adb, transport)
    slots = reg.read()
    identities = reg.identities()
    try:
        lines = invoke(['mdns', 'services']).splitlines()
    except Exception:
        lines = []
    advertisements = {}
    tls_advertisements = set()
    for line in lines[:256]:
        fields = line.split()
        if len(fields) < 3 or fields[-2] not in ('_adb-tls-connect._tcp','_adb._tcp'): continue
        service_name=' '.join(fields[:-2]); service_type=fields[-2]; endpoint=fields[-1]
        for name, known in identities.items():
            serial = known.get('serial', '') if isinstance(known, dict) else ''
            matches=bool(serial and (service_name.startswith('adb-'+serial+'-') or (service_type=='_adb._tcp' and service_name=='adb-'+serial)))
            if matches and re.fullmatch(r'[A-Za-z0-9._:-]{1,128}',endpoint) and network_endpoint(endpoint):
                advertisements.setdefault(name, []).append(endpoint)
                if service_type=='_adb-tls-connect._tcp': tls_advertisements.add((name,endpoint))
    try:
        budget(); connected = {d['serial'] for d in adb.devices() if d['state'] == 'device'}
    except Exception:
        connected = set()
    for name, current in slots.items():
        known = identities.get(name)
        if not current or not isinstance(known, dict) or not known.get('serial') or not known.get('model'): continue
        old = previous.get('devices', {}).get(name, {})
        item = {'last_known_transport': old.get('last_known_transport', current), 'observed_port': old.get('observed_port'), 'outcome': 'unavailable'}
        if old.get('transport_kind') == 'tls': item['transport_kind'] = 'tls'
        if isinstance(old.get('boot_watch'),dict): item['boot_watch']=old['boot_watch']
        result['devices'][name] = item
        item['_slot']=name
        presence_observed=False
        try:
            budget()
            key = hashlib.sha256(known['serial'].encode()).hexdigest()
            with lock(reg.root/'locks'/(key+'.lock'), timeout=min(.1, max(.01,end-time.monotonic()))):
                if reg.read().get(name) != current or reg.device_identity(name) != known:
                    item['outcome'] = 'registry_changed'; continue
                if reg.lease(known['serial']):
                    item['outcome'] = 'leased'; continue
                # Preserve a working, identity-verified binding. A new mDNS
                # advertisement is a recovery candidate, not a reason to churn
                # between simultaneous TLS and legacy transports.
                candidates = [current] if current in connected and network_endpoint(current) else []
                candidates.extend(endpoint for endpoint in list(dict.fromkeys(advertisements.get(name, [])))[:4] if endpoint not in candidates)
                # A verified previous TLS endpoint may recover when mDNS is temporarily absent.
                prior = old.get('last_known_transport')
                if old.get('transport_kind') == 'tls' and network_endpoint(prior) and prior not in candidates:
                    candidates.append(prior)
                # Retry the registered network transport even if an old status lost its kind.
                if network_endpoint(current) and current not in candidates:
                    candidates.append(current)
                for endpoint in candidates:
                    budget()
                    if endpoint not in connected:
                        try: invoke(['connect', endpoint])
                        except Exception: continue
                    try:
                        if identity(endpoint) != known:
                            item['outcome'] = 'identity_mismatch'; continue
                    except Exception: continue
                    # Re-check lease under the same device lock before mutation.
                    if reg.lease(known['serial']): item['outcome'] = 'leased'; break
                    if endpoint != current:
                        reg.bind(name, endpoint, known, rebind=True)
                    kind = 'tls' if (name,endpoint) in tls_advertisements or (endpoint == prior and old.get('transport_kind') == 'tls') else None
                    item.update(last_known_transport=endpoint, observed_port=endpoint.rsplit(':',1)[-1], outcome='connected')
                    if kind: item['transport_kind'] = kind
                    else: item.pop('transport_kind', None)
                    break
                else:
                    # No fallback rebind: preserve a verified existing legacy or TLS binding.
                    if current in connected:
                        try:
                            if identity(current) == known:
                                item.update(last_known_transport=current, outcome='connected_existing')
                                if current == prior and old.get('transport_kind') == 'tls': item['transport_kind'] = 'tls'
                        except Exception: pass
                if item['outcome'] in ('connected','connected_existing'):
                    boot_watch(reg,adb,known,item['last_known_transport'],item,old.get('boot_watch'))
                    presence_observed=True
                    observe_control_presence(reg,adb,known,item['last_known_transport'],name,recovery_state,end)
                    recover_worker(reg,adb,known,item['last_known_transport'],lock,old,item,end,recovery_state,iteration,already_locked=True)
                    recover_controls(reg,adb,known,item['last_known_transport'],item,end,recovery_state,iteration)
        except TimeoutError:
            item['outcome'] = 'busy_or_timeout'
        except Exception:
            item['outcome'] = 'error'
        finally:
            if not presence_observed: update_control_presence(reg,recovery_state,known['serial'],{},time.time())
            item.pop('_slot',None)
    reg._atomic_json(state_path, result)
    return result


def main():
    global args
    args = p.parse_args()
    if not 1 <= args.deadline <= 25: p.error('deadline must be 1..25 seconds')
    sys.path.insert(0, args.fleet_dir)
    from registry import Registry, lock
    from adb import Adb
    from fleet import physical_identity
    try:
        result = run_once(Registry(args.registry), Adb(args.adb, 2), physical_identity, lock, args.deadline)
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except Exception as exc:
        print('reconnect failed: ' + type(exc).__name__, file=sys.stderr)
        return 1

if __name__ == '__main__': sys.exit(main())
