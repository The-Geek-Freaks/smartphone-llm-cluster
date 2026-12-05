"""Private phone-fleet dashboard. Run on the fleet host with Python 3.11+."""
import collections, concurrent.futures, contextlib, copy, datetime, hashlib, hmac, http.client, importlib.util, ipaddress, json, math, os, re, select, socket, subprocess, sys, tempfile, threading, time, unicodedata, urllib.error, urllib.request, uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit, parse_qs

ROOT=Path(os.environ.get('PHONE_CLUSTER_ROOT', Path.home()/'.local/share/phone-cluster'))
sys.path.insert(0,str(ROOT/'fleet'))
from registry import Registry, lock
from adb import Adb, AdbError
from fleet import physical_identity
import thermal_policy as legacy_thermal
import ui_contract
import balancer, replica_pool, app_keeper, phone_signals, front_keeper, question_route, agent_api
REG=Registry(ROOT/'state/registry.json')
STATIC=Path(__file__).resolve().parent.parent/'static'
HEADROOM=int(os.environ.get('DASHBOARD_HEADROOM_BYTES','1073741824'))
HOSTS=set(os.environ.get('DASHBOARD_HOSTS','192.168.1.10:47832,100.64.0.10:47832').split(','))
PEERS=[ipaddress.ip_network(x) for x in os.environ.get('DASHBOARD_PEERS','192.168.1.0/24,100.64.0.0/10').split(',')]
METRICS=('cpu_percent','memory_used_bytes','memory_total_bytes','memory_available_bytes','storage_total_bytes','storage_used_bytes','storage_available_bytes','temperature_c','battery_percent','thermal_status','loaded_model','live_tokens_per_second','last_request_tokens_per_second')
UNITS={'cpu_percent':'percent','memory_used_bytes':'bytes','memory_total_bytes':'bytes','memory_available_bytes':'bytes','storage_total_bytes':'bytes','storage_used_bytes':'bytes','storage_available_bytes':'bytes','temperature_c':'celsius','battery_percent':'percent','live_tokens_per_second':'tokens_per_second','last_request_tokens_per_second':'tokens_per_second'}
CACHE={'schema_version':1,'generated_at':None,'collector':{'state':'starting','last_success_at':None},'devices':[],'model_memory':{}}
HISTORY=collections.defaultdict(lambda: collections.deque(maxlen=1440)); HISTORY_BINDINGS={}
MUTEX=threading.Lock(); CHAT=threading.BoundedSemaphore(2); ACTIVE_CHATS=set(); CLUSTER_OP_LOCK=threading.Lock(); CONTROL=None; CORE=None
# Whole-model copies on several phones: POOL owns the phones, BALANCER picks the copy for each request.
POOL=None; BALANCER=balancer.Balancer(); POOL_OP_LOCK=threading.Lock()
AGENT=None   # the agents' interface and the services on the phones (agent_api.Api)

def private_ip(ip): return ip.is_private or ip in ipaddress.ip_network('100.64.0.0/10')
def safe_label(value):
    return value[:80] if isinstance(value,str) and all(32<=ord(c)<127 for c in value) else None
def safe_device_name(value):
    if not isinstance(value,str): return None
    value=value.strip()
    if not value or value.lower() in ('null','none','unknown') or len(value)>100 or any(unicodedata.category(c).startswith('C') for c in value): return None
    return value
def display_device_name(transport,identity):
    model=safe_device_name(identity.get('model'))
    device=safe_device_name(safe_adb_run(transport,'settings','get','global','device_name'))
    market=safe_device_name(safe_adb_run(transport,'getprop','ro.product.marketname'))
    if device and (not model or device.casefold()!=model.casefold()): return device
    if market: return market
    if device and (not model or not re.fullmatch(r'[A-Za-z0-9_-]+',model)): return device
    if model=='SM-M135F': return 'Galaxy M13'
    if model=='NX669J': return 'REDMAGIC 6'
    maker=safe_device_name(safe_adb_run(transport,'getprop','ro.product.manufacturer'))
    if model and maker and not model.casefold().startswith(maker.casefold()): return maker+' '+model
    return model

NAME_PATH=REG.root/'dashboard-device-names.json'
NAME_LOCK=threading.Lock(); NAME_CACHE={}
def load_names(path=NAME_PATH):
    try:
        with Path(path).open('rb') as f: raw=f.read(131073)
        if len(raw)>131072: return {}
        data=json.loads(raw)
        if not isinstance(data,dict) or data.get('version')!=1 or not isinstance(data.get('devices'),dict): return {}
        result={}
        for key,value in list(data['devices'].items())[:256]:
            if not isinstance(key,str) or not re.fullmatch(r'[0-9a-f]{64}',key) or not isinstance(value,dict): continue
            name=safe_device_name(value.get('name')); stamp=value.get('observed_at')
            try:
                parsed=datetime.datetime.fromisoformat(stamp.replace('Z','+00:00'))
                if parsed.tzinfo is None or parsed>datetime.datetime.now(datetime.timezone.utc)+datetime.timedelta(minutes=1): continue
            except (ValueError,TypeError,AttributeError): continue
            if name: result[key]={'name':name,'observed_at':stamp}
        return result
    except (OSError,ValueError,TypeError): return {}
def save_observed_name(identity_hash,name,stamp,path=NAME_PATH):
    if not isinstance(identity_hash,str) or not re.fullmatch(r'[0-9a-f]{64}',identity_hash) or not safe_device_name(name): return
    with NAME_LOCK:
        NAME_CACHE[identity_hash]={'name':name,'observed_at':stamp}
        keep=dict(sorted(NAME_CACHE.items(),key=lambda x:x[1]['observed_at'],reverse=True)[:256])
        path=Path(path); path.parent.mkdir(parents=True,exist_ok=True)
        fd,tmp=tempfile.mkstemp(prefix='.dashboard-names-',dir=path.parent)
        try:
            with os.fdopen(fd,'w',encoding='utf8') as f:
                if hasattr(os,'fchmod'): os.fchmod(f.fileno(),0o600)
                json.dump({'version':1,'devices':keep},f,separators=(',',':'),ensure_ascii=False); f.flush(); os.fsync(f.fileno())
            os.replace(tmp,path)
        finally:
            if os.path.exists(tmp): os.unlink(tmp)
def now(): return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='seconds').replace('+00:00','Z')
def metric(value=None, source=None, stamp=None, stale=False): return {'value':value,'observed_at':stamp,'source':source,'stale':stale}
def data_filesystem(raw):
    """Parse only the selected /data filesystem from toybox or legacy df -k."""
    if not isinstance(raw,str) or len(raw)>16384: return None
    for line in raw.splitlines():
        fields=line.split()
        if len(fields)<6 or not re.fullmatch(r'\d+',fields[1]) or not re.fullmatch(r'\d+',fields[2]) or not re.fullmatch(r'\d+',fields[3]): continue
        mount=fields[-1]
        if mount!='/data' and not mount.startswith('/data/') and not (mount.startswith('/storage/emulated/0/') and all(part not in ('','.','..') for part in mount[len('/storage/emulated/0/'):].split('/'))): continue
        total,used,available=(int(fields[index]) for index in (1,2,3))
        if not 0<total<=2**53//1024 or used>total or available>total or used+available>total: return None
        return total*1024,used*1024,available*1024
    return None
def topology_digest(endpoints):
    return hashlib.sha256(json.dumps(endpoints,separators=(',',':')).encode()).hexdigest()
DEFAULT_PORTS={'rpc':50052,'status':50053,'api':8080,'bench':50059}
def parse_device_ports(raw):
    def unique(pairs):
        value={}
        for key,item in pairs:
            if key in value: raise ValueError('duplicate_port')
            value[key]=item
        return value
    data=json.loads(raw,object_pairs_hook=unique)
    if not isinstance(data,dict) or set(data)-set(DEFAULT_PORTS): raise ValueError('invalid_ports')
    ports={**DEFAULT_PORTS,**data}
    if any(type(x) is not int or not 1024<=x<=65535 or x==8081 for x in ports.values()) or len(set(ports.values()))!=4: raise ValueError('invalid_ports')
    return ports
def read_device_ports(transport):
    proc=subprocess.run(['adb','-s',transport,'shell','run-as','com.distai.app','cat','files/ports.json'],capture_output=True,timeout=3,check=False)
    if proc.returncode:
        error=proc.stderr.decode('utf8','replace').strip()
        if error=='cat: files/ports.json: No such file or directory': return dict(DEFAULT_PORTS)
        raise ValueError('ports_unavailable')
    if len(proc.stdout)>4096: raise ValueError('invalid_ports')
    return parse_device_ports(proc.stdout)
class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs): return None
PHONE_OPENER=urllib.request.build_opener(urllib.request.ProxyHandler({}),NoRedirect())
class TimedPhoneResponse:
    def __init__(self,response,connection,timer): self.response=response; self.connection=connection; self.timer=timer
    def __getattr__(self,name): return getattr(self.response,name)
    def __enter__(self): return self
    def __exit__(self,*args):
        self.timer.cancel()
        try: self.response.close()
        finally: self.connection.close()
def phone_open(request,timeout,deadline=None,connected=None):
    # connected(sock) is called as soon as the connection exists, before the request is sent.
    if deadline is None: return PHONE_OPENER.open(request,timeout=timeout)
    if isinstance(request,str): url=request; method='GET'; body=None; headers={}
    elif isinstance(request,urllib.request.Request):
        url=request.full_url; method=request.get_method(); body=request.data; headers=dict(request.header_items())
        if method!='POST' or not isinstance(body,bytes) or len(body)>65536: raise ValueError('invalid_timed_request')
    else: raise ValueError('invalid_timed_request')
    parts=urlsplit(url)
    if parts.scheme!='http' or not parts.hostname or parts.username or parts.password or parts.query or parts.fragment: raise ValueError('invalid_timed_request')
    ip=ipaddress.ip_address(parts.hostname)
    if not private_ip(ip) or not parts.port or not 1024<=parts.port<=65535: raise ValueError('invalid_timed_request')
    remaining=deadline-time.monotonic()
    if remaining<=0: raise TimeoutError('deadline')
    conn=http.client.HTTPConnection(str(ip),parts.port,timeout=min(timeout,remaining))
    timer=None
    try:
        conn.connect()
        if connected is not None: connected(conn.sock)
        remaining=deadline-time.monotonic()
        if remaining<=0: raise TimeoutError('deadline')
        timer=threading.Timer(remaining,shutdown_socket,args=(conn.sock,)); timer.daemon=True; timer.start()
        # Connection establishment is short; a non-streaming generation may
        # legitimately wait longer for its response headers. The absolute
        # timer still bounds the complete operation, including its body.
        conn.sock.settimeout(remaining)
        headers['Connection']='close'
        conn.request(method,parts.path,body=body,headers=headers)
        return TimedPhoneResponse(conn.getresponse(),conn,timer)
    except BaseException:
        if timer: timer.cancel()
        conn.close()
        raise

def getjson(url):
    with phone_open(url,timeout=2) as r:
        raw=r.read(262145)
        if len(raw)>262144: raise ValueError('oversized response')
        value=json.loads(raw)
        if not isinstance(value,dict): raise ValueError('bad response')
        return value

def shutdown_socket(sock):
    try: sock.shutdown(socket.SHUT_RDWR)
    except OSError: pass

def monitor_disconnect(client,upstream,stop):
    while not stop.is_set():
        try:
            readable,_,_=select.select([client],[],[],0.5)
            if readable and client.recv(1,socket.MSG_PEEK)==b'':
                shutdown_socket(upstream); return
        except OSError:
            shutdown_socket(upstream); return

def final_tokens(event):
    timings=event.get('timings') if isinstance(event,dict) else None
    count=timings.get('predicted_n') if isinstance(timings,dict) else None
    return count if type(count) is int and 0<count<=1000000 else None

def final_rate(event):
    timings=event.get('timings') if isinstance(event,dict) else None
    rate=timings.get('predicted_per_second') if isinstance(timings,dict) else None
    return rate if type(rate) in (float,int) and math.isfinite(rate) and 0<rate<=1000000 else None

def empty_preservation():
    return {'state':'unknown','shared_storage_complete':None,'verified_files':None,'verified_bytes':None,
        'user_files_complete':None,'scope':None,'scope_version':None,'excluded_counts':None,
        'pending_files':None,'error_count':None,'media_count':None,'media_status':None,
        'archive_count':None,'archive_status':None,'private_app_data':None,'accepted_gap':None,'accepted_pending':None,'accepted_gaps':[],'updated_at':None,'stale':False}

def read_preservation():
    try:
        with (REG.root/'preservation-status.json').open('rb') as f: raw=f.read(1048577)
        if len(raw)>1048576: return {}
        data=json.loads(raw)
        return data.get('devices',{}) if isinstance(data,dict) and data.get('schema_version')==1 and isinstance(data.get('devices'),dict) else {}
    except (OSError,ValueError,TypeError): return {}

def preservation_receipt(item,expected,now_time,identity=None):
    result=empty_preservation()
    if not isinstance(item,dict): return None
    if item.get('identity_sha256')!=expected: return None
    stamp=item.get('checked_at')
    try:
        if not isinstance(stamp,str): return None
        parsed=datetime.datetime.fromisoformat(stamp.replace('Z','+00:00'))
        if parsed.tzinfo is None: return None
        age=(now_time or datetime.datetime.now(datetime.timezone.utc))-parsed
        if age.total_seconds() < -60: return None
    except (ValueError,TypeError,OverflowError): return None
    states={'shared_storage_complete','user_files_complete','partial','battery_hold','busy_or_failed','offline','not_enrolled','timeout','failed'}
    status=item.get('status')
    if not isinstance(status,str) or status not in states: return None
    result['state']=status; result['updated_at']=stamp; result['stale']=age.total_seconds()>3600
    scope=item.get('scope'); version=item.get('scope_version')
    valid_v2=scope=='user_files_v2' and type(version) is int and version==2
    if status=='user_files_complete' and (not valid_v2 or item.get('user_files_complete') is not True or item.get('shared_storage_complete') is not False): return None
    if valid_v2:
        result['scope']='user_files_v2'; result['scope_version']=2
        if type(item.get('user_files_complete')) is bool: result['user_files_complete']=item['user_files_complete']
        excluded=item.get('excluded')
        if isinstance(excluded,dict) and set(excluded)<= {'installer_package','cache_or_temp'} and all(type(v) is int and 0<=v<=1000000000 for v in excluded.values()): result['excluded_counts']=dict(excluded)
    elif scope in ('shared_storage','selected_prefix'): result['scope']=scope
    complete=item.get('shared_storage_complete')
    if type(complete) is bool: result['shared_storage_complete']=complete
    def count(key):
        value=item.get(key)
        return value if type(value) is int and 0<=value<=1000000000 else None
    copied=count('copied'); existing=count('verified_existing')
    if copied is not None and existing is not None: result['verified_files']=copied+existing
    result['pending_files']=count('pending'); result['error_count']=count('errors')
    if item.get('private_app_data')=='not_verified': result['private_app_data']='not_verified'
    def accept(kind,count=None):
        gap={'kind':kind}
        if count is not None: gap['count']=count
        result['accepted_gaps'].append(gap)
        # Legacy primary fields remain for older consumers.  They never
        # represent more than the first accepted exception.
        if result['accepted_gap'] is None:
            result['accepted_gap']=kind; result['accepted_pending']=count
    inventory_gap=item.get('accepted_inventory_gap')
    residual_ok=(item.get('inventory_complete') is False and item.get('scope_complete') is True and item.get('whole_device_complete') is False)
    preload={'version':1,'decision':'user_accepted_unavailable_preload','path':'Preload','reason':'ordinary_adb_permission_denied','physical_identity_sha256':expected}
    android={'version':1,'decision':'user_accepted_unavailable_android_app_dirs','paths':['Android/data','Android/obb'],'reason':'ordinary_adb_permission_denied','physical_identity_sha256':expected}
    if inventory_gap in (preload,android): accept('preload' if inventory_gap.get('decision')==preload['decision'] else 'android_app_dirs')
    elif inventory_gap in (dict(preload,residual_unknown_scope=True,reachable_paths_retained=True),dict(android,residual_unknown_scope=True,reachable_paths_retained=True)) and residual_ok:
        accept('preload' if inventory_gap.get('decision')==preload['decision'] else 'android_app_dirs')
    file_gap=item.get('accepted_file_gap'); paths=file_gap.get('path_sha256') if isinstance(file_gap,dict) else None
    if isinstance(file_gap,dict) and set(file_gap)=={'version','decision','reason','path_sha256','physical_identity_sha256'} and file_gap.get('version')==1 and file_gap.get('decision')=='user_accepted_unreadable_app_files' and file_gap.get('reason')=='batch_remote_failure' and file_gap.get('physical_identity_sha256')==expected and item.get('physical_identity_sha256') in (None,expected) and isinstance(paths,list) and len(paths)==8 and len(set(paths))==8 and all(isinstance(value,str) and re.fullmatch(r'[0-9a-f]{64}',value) for value in paths) and item.get('accepted_pending')==8:
        accept('protected_app_files',8)
    source_gap=item.get('accepted_source_gap'); source_paths=source_gap.get('path_sha256') if isinstance(source_gap,dict) else None
    if isinstance(source_gap,dict) and set(source_gap)=={'version','decision','category','reason','count','path_sha256','inventory_fingerprint_sha256','physical_identity_sha256'} and source_gap.get('version')==1 and source_gap.get('decision')=='user_accepted_currently_missing_messenger_source_paths' and source_gap.get('category')=='historically_missing_source' and source_gap.get('reason')=='fresh_complete_inventory_absent_unarchived' and source_gap.get('physical_identity_sha256')==expected and type(source_gap.get('count')) is int and 1<=source_gap['count']<=1000000000 and isinstance(source_paths,list) and len(source_paths)==source_gap['count'] and source_paths==sorted(source_paths) and len(set(source_paths))==len(source_paths) and all(isinstance(value,str) and re.fullmatch(r'[0-9a-f]{64}',value) for value in source_paths) and isinstance(source_gap.get('inventory_fingerprint_sha256'),str) and re.fullmatch(r'[0-9a-f]{64}',source_gap['inventory_fingerprint_sha256']):
        accept('missing_messenger_source',source_gap['count'])
    serial=identity.get('serial') if isinstance(identity,dict) else None; model=identity.get('model') if isinstance(identity,dict) else None
    generic_physical=hashlib.sha256((serial+'\0'+model).encode()).hexdigest() if isinstance(serial,str) and isinstance(model,str) else None
    if isinstance(source_gap,dict) and set(source_gap)=={'version','decision','category','reason','count','path_sha256','inventory_fingerprint_sha256','physical_identity_sha256'} and source_gap.get('version')==1 and source_gap.get('decision')=='user_accepted_currently_missing_source_paths' and source_gap.get('category')=='historically_missing_source' and source_gap.get('reason')=='fresh_complete_inventory_absent_unarchived' and source_gap.get('physical_identity_sha256')==generic_physical and item.get('physical_identity_sha256') in (None,generic_physical) and item.get('scope')=='user_files_v2' and item.get('inventory_complete') is True and type(source_gap.get('count')) is int and 1<=source_gap['count']<=1000000000 and isinstance(source_paths,list) and len(source_paths)==source_gap['count'] and source_paths==sorted(source_paths) and len(set(source_paths))==len(source_paths) and all(isinstance(value,str) and re.fullmatch(r'[0-9a-f]{64}',value) for value in source_paths) and isinstance(source_gap.get('inventory_fingerprint_sha256'),str) and re.fullmatch(r'[0-9a-f]{64}',source_gap['inventory_fingerprint_sha256']):
        accept('missing_source',source_gap['count'])
    unreadable_reasons=file_gap.get('pending_reason_sha256') if isinstance(file_gap,dict) else None
    if isinstance(file_gap,dict) and set(file_gap)=={'version','decision','category','reason','count','path_sha256','pending_reason_sha256','inventory_fingerprint_sha256','physical_identity_sha256'} and file_gap.get('version')==1 and file_gap.get('decision')=='user_accepted_currently_unreadable_source_files' and file_gap.get('category')=='currently_unreadable_source' and file_gap.get('reason')=='fresh_regular_file_direct_eacces' and file_gap.get('physical_identity_sha256')==generic_physical and item.get('physical_identity_sha256') in (None,generic_physical) and item.get('scope')=='user_files_v2' and item.get('inventory_complete') is True and type(file_gap.get('count')) is int and 1<=file_gap['count']<=1000000000 and isinstance(paths,list) and isinstance(unreadable_reasons,list) and len(paths)==len(unreadable_reasons)==file_gap['count'] and paths==sorted(paths) and unreadable_reasons==sorted(unreadable_reasons) and len(set(paths))==len(paths) and len(set(unreadable_reasons))==len(unreadable_reasons) and all(isinstance(value,str) and re.fullmatch(r'[0-9a-f]{64}',value) for value in paths+unreadable_reasons) and isinstance(file_gap.get('inventory_fingerprint_sha256'),str) and re.fullmatch(r'[0-9a-f]{64}',file_gap['inventory_fingerprint_sha256']):
        accept('unreadable_source',file_gap['count'])
    retained_gap=item.get('accepted_retained_source_gap'); retained_paths=retained_gap.get('path_sha256') if isinstance(retained_gap,dict) else None; retained_archives=retained_gap.get('previous_archive_sha256') if isinstance(retained_gap,dict) else None
    if isinstance(retained_gap,dict) and set(retained_gap)=={'version','decision','category','reason','count','path_sha256','previous_archive_sha256','inventory_fingerprint_sha256','physical_identity_sha256'} and retained_gap.get('version')==1 and retained_gap.get('decision')=='user_accepted_retained_archive_source_disappeared' and retained_gap.get('category')=='historically_archived_source_disappeared' and retained_gap.get('reason')=='latest_snapshot_unverified' and retained_gap.get('physical_identity_sha256')==generic_physical and item.get('physical_identity_sha256') in (None,generic_physical) and type(retained_gap.get('count')) is int and 1<=retained_gap['count']<=1000000000 and isinstance(retained_paths,list) and isinstance(retained_archives,list) and len(retained_paths)==len(retained_archives)==retained_gap['count'] and retained_paths==sorted(retained_paths) and len(set(retained_paths))==len(retained_paths) and all(isinstance(value,str) and re.fullmatch(r'[0-9a-f]{64}',value) for value in retained_paths+retained_archives) and isinstance(retained_gap.get('inventory_fingerprint_sha256'),str) and re.fullmatch(r'[0-9a-f]{64}',retained_gap['inventory_fingerprint_sha256']):
        accept('retained_archive_source',retained_gap['count'])
    return result

def preservation_attempt(item,expected,now_time):
    if not isinstance(item,dict) or item.get('identity_sha256')!=expected: return None
    state=item.get('state'); allowed={'scanning','copying','revalidating','completed','failed','interrupted','battery_hold','busy'}
    if not isinstance(state,str) or state not in allowed: return None
    stamp=item.get('updated_at')
    try:
        parsed=datetime.datetime.fromisoformat(stamp.replace('Z','+00:00'))
        if parsed.tzinfo is None: return None
        age=(now_time or datetime.datetime.now(datetime.timezone.utc))-parsed
        if age.total_seconds() < -60: return None
    except (ValueError,TypeError,AttributeError,OverflowError): return None
    result={'state':state,'started_at':None,'updated_at':stamp,'finished_at':None,'stale':age.total_seconds()>(60 if state in ('scanning','copying','revalidating') else 3600)}
    for key in ('started_at','finished_at'):
        value=item.get(key)
        try:
            parsed=datetime.datetime.fromisoformat(value.replace('Z','+00:00'))
            if parsed.tzinfo is not None: result[key]=value
        except (ValueError,TypeError,AttributeError): pass
    for key in ('current_file_total_bytes','current_file_copied_bytes','unique_verified_paths','archived_versions','verified_archive_bytes','pending','inventory_files','processed_this_pass'):
        value=item.get(key); result[key]=value if type(value) is int and 0<=value<=2**53-1 else None
    if result['current_file_total_bytes'] is not None and result['current_file_copied_bytes'] is not None and result['current_file_copied_bytes']>result['current_file_total_bytes']:
        result['current_file_total_bytes']=None; result['current_file_copied_bytes']=None
    value=item.get('failure_type'); result['failure_type']=value if isinstance(value,str) and re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]{0,63}',value) else None
    return result

def preservation_record(data,name,identity,now_time=None):
    item=data.get(name) if isinstance(data,dict) else None
    if not isinstance(item,dict) or not isinstance(identity,dict) or not isinstance(identity.get('serial'),str): return None
    expected=hashlib.sha256(identity['serial'].encode()).hexdigest()
    current=preservation_receipt(item,expected,now_time,identity)
    previous=preservation_receipt(item.get('last_verified'),expected,now_time,identity)
    if previous is None and current and current['state'] in ('partial','shared_storage_complete','user_files_complete'): previous=copy.deepcopy(current)
    attempt=preservation_attempt(item.get('attempt'),expected,now_time)
    if current is None and previous is None and attempt is None: return None
    result=current if current is not None else empty_preservation()
    result['attempt']=attempt; result['last_verified']=previous
    return result

def read_public_scopes():
    result=[]
    paths=sorted(REG.root.glob('preservation-public-*-status.json'))
    truncated=len(paths)>32
    for path in paths[:32]:
        match=re.fullmatch(r'preservation-public-([A-F0-9]{4}-[A-F0-9]{4})-status\.json',path.name)
        if not match or path.is_symlink(): continue
        data=read_bounded_json(path)
        if not isinstance(data,dict) or data.get('schema_version')!=1 or not isinstance(data.get('devices'),dict): continue
        uuid=match.group(1)
        result.append((uuid,data['devices'],ingest_summaries(REG.root/('preservation-public-'+uuid+'-ingest-status.json')),ingest_summaries(REG.root/('preservation-public-'+uuid+'-destinations.json'))))
    return result,truncated

def source_scopes(internal,public,name,identity,now_time=None):
    fields=('state','attempt','last_verified','media_count','media_pending','media_status','media_observed_at','media_stale','accepted_gap','accepted_pending','accepted_gaps')
    scopes=[dict(kind='internal',binding='confirmed' if isinstance(identity,dict) and isinstance(identity.get('serial'),str) else 'pending',**{k:(internal or {}).get(k) for k in fields})]
    if not isinstance(identity,dict) or not isinstance(identity.get('serial'),str): return scopes
    serial=identity['serial']; physical=hashlib.sha256(serial.encode()).hexdigest()
    for uuid,devices,ingestion,destinations in public:
        item=devices.get(name) if isinstance(devices,dict) else None
        if not isinstance(item,dict) or item.get('identity_sha256')!=physical: continue
        key=hashlib.sha256((serial+'\0public:'+uuid).encode()).hexdigest()
        bound=item.get('physical_identity_sha256')==physical and item.get('archive_namespace_sha256')==key and item.get('volume_uuid')==uuid and item.get('scope')=='public_volume_user_files_v2'
        attempt=preservation_attempt(item.get('attempt'),physical,now_time)
        if not bound and not (attempt and attempt['state'] in ('scanning','copying','revalidating') and not attempt['stale']): continue
        def receipt(value):
            if not isinstance(value,dict) or value.get('physical_identity_sha256')!=physical or value.get('archive_namespace_sha256')!=key or value.get('volume_uuid')!=uuid or value.get('scope')!='public_volume_user_files_v2': return None
            data=dict(value,scope='user_files_v2')
            parsed=preservation_receipt(data,physical,now_time)
            if parsed: parsed['scope']='public_volume_user_files_v2'
            return parsed
        current=receipt(item) if bound else None; previous=receipt(item.get('last_verified')) if bound else None
        if previous is None and current and current['state'] in ('partial','user_files_complete'): previous=copy.deepcopy(current)
        summary=current or empty_preservation(); summary['attempt']=attempt; summary['last_verified']=previous
        if bound:
            namespace_identity={'serial':serial+'\0public:'+uuid}
            summary=join_ingest(summary,ingestion.get(name),namespace_identity,now_time)
            summary=join_destinations(summary,destinations.get(name),namespace_identity,now_time)
        scopes.append(dict(kind='public_volume',binding='confirmed' if bound else 'pending',**{k:summary.get(k) for k in fields}))
    return scopes

def ingest_summaries(path=None):
    try:
        with Path(path or REG.root/'preservation-ingest-status.json').open('rb') as f: raw=f.read(1048577)
        if len(raw)>1048576: return {}
        data=json.loads(raw)
        return data.get('devices',{}) if isinstance(data,dict) and data.get('schema_version')==1 and isinstance(data.get('devices'),dict) else {}
    except (OSError,ValueError,TypeError): return {}

def read_bounded_json(path,limit=1048576):
    try:
        with Path(path).open('rb') as f: raw=f.read(limit+1)
        if len(raw)>limit: return {}
        data=json.loads(raw)
        return data if isinstance(data,dict) else {}
    except (OSError,ValueError,TypeError): return {}

def cleanup_summary(data,name,identity,now_time=None):
    if not isinstance(data,dict) or data.get('schema_version')!=1 or not isinstance(identity,dict) or not isinstance(identity.get('serial'),str): return None
    states=data.get('devices'); hashes=data.get('identity_sha256'); observed=data.get('observed_at')
    if not all(isinstance(x,dict) for x in (states,hashes,observed)): return None
    if hashes.get(name)!=hashlib.sha256(identity['serial'].encode()).hexdigest(): return None
    state=states.get(name); stamp=observed.get(name)
    if state not in ('waiting_backup','needs_recheck','ready_dry_run','applied'): return None
    try:
        parsed=datetime.datetime.fromisoformat(stamp.replace('Z','+00:00'))
        if parsed.tzinfo is None: return None
        age=((now_time or datetime.datetime.now(datetime.timezone.utc))-parsed).total_seconds()
        if age < -60: return None
    except (ValueError,TypeError,AttributeError,OverflowError): return None
    return {'state':state,'observed_at':stamp,'stale':age>3600,'historical':state=='applied'}

def cleanup_progress(name,identity,now_time=None):
    """Project one identity-bound, atomic media-cleanup progress record."""
    if not isinstance(name,str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,80}',name) or not isinstance(identity,dict) or not isinstance(identity.get('serial'),str): return None
    path=REG.root/('verified-media-cleanup-'+name+'.json')
    try:
        if path.is_symlink(): return None
    except OSError: return None
    data=read_bounded_json(path,65536)
    required={'version','slot','identity_sha256','scope','state','started_at','updated_at','selected_files','unlinked_files','logical_bytes_removed','held_files','source_recreated'}; free={'data_free_before_kib','data_free_after_kib'}
    if not required<=set(data) or set(data)-required-free or data.get('version')!=1 or data.get('slot')!=name or data.get('identity_sha256')!=hashlib.sha256(identity['serial'].encode()).hexdigest() or data.get('scope') not in ('internal','public_volume') or data.get('state') not in ('running','batch_complete','held','failed'): return None
    counts=('selected_files','unlinked_files','logical_bytes_removed','held_files','source_recreated')
    if any(type(data.get(key)) is not int or not 0<=data[key]<=2**53-1 for key in counts) or data['unlinked_files']>data['selected_files'] or data['source_recreated']>data['selected_files']: return None
    free=('data_free_before_kib','data_free_after_kib')
    if any(value is not None and (type(value) is not int or not 0<=value<=2**53-1) for value in (data.get(key) for key in free)): return None
    try:
        started=datetime.datetime.fromisoformat(data['started_at'].replace('Z','+00:00')); updated=datetime.datetime.fromisoformat(data['updated_at'].replace('Z','+00:00'))
        if started.tzinfo is None or updated.tzinfo is None or updated<started: return None
        age=((now_time or datetime.datetime.now(datetime.timezone.utc))-updated).total_seconds()
        if age < -60: return None
    except (ValueError,TypeError,AttributeError,OverflowError): return None
    return {'state':data['state'],'scope':data['scope'],'updated_at':data['updated_at'],'stale':age>(60 if data['state']=='running' else 3600),'selected_files':data['selected_files'],'unlinked_files':data['unlinked_files'],'logical_bytes_removed':data['logical_bytes_removed'],'held_files':data['held_files'],'source_recreated':data['source_recreated']}

def benchmark_phase(data,now_time=None):
    if not isinstance(data,dict): return {'state':'unknown','reason_code':None,'observed_at':None,'stale':False}
    state=data.get('status'); stamp=data.get('observed_utc')
    if state not in ('waiting','checking','ready','running','completed','failed','waiting_or_failed'): return {'state':'unknown','reason_code':None,'observed_at':None,'stale':False}
    try:
        parsed=datetime.datetime.fromisoformat(stamp.replace('Z','+00:00'))
        if parsed.tzinfo is None: raise ValueError()
        age=((now_time or datetime.datetime.now(datetime.timezone.utc))-parsed).total_seconds()
        if age < -60: raise ValueError()
    except (ValueError,TypeError,AttributeError,OverflowError): return {'state':'unknown','reason_code':None,'observed_at':None,'stale':False}
    reason=data.get('reason_code'); reason=reason if reason in ('backup_active','backup_incomplete','cleanup_incomplete','benchmark_failed') else None
    return {'state':state,'reason_code':reason,'observed_at':stamp,'stale':age>(120 if state in ('checking','running') else 3600)}

def destination_summaries():
    return ingest_summaries(REG.root/'preservation-destinations.json')

def join_destinations(preservation,record,identity,now_time=None):
    if not isinstance(record,dict) or not isinstance(identity,dict) or not isinstance(identity.get('serial'),str): return preservation
    if record.get('identity_sha256')!=hashlib.sha256(identity['serial'].encode()).hexdigest(): return preservation
    stamp=record.get('checked_at')
    try:
        parsed=datetime.datetime.fromisoformat(stamp.replace('Z','+00:00'))
        if parsed.tzinfo is None: return preservation
        age=(now_time or datetime.datetime.now(datetime.timezone.utc))-parsed
        if age.total_seconds() < -60: return preservation
    except (ValueError,TypeError,AttributeError,OverflowError): return preservation
    result=copy.deepcopy(preservation) if isinstance(preservation,dict) else empty_preservation()
    media=record.get('media'); archive=record.get('archive')
    prior=result.get('media_observed_at')
    try: prior_time=datetime.datetime.fromisoformat(prior.replace('Z','+00:00')) if isinstance(prior,str) else None
    except ValueError: prior_time=None
    newer=prior_time is None or prior_time.tzinfo is None or parsed>=prior_time
    if newer and isinstance(media,dict) and media.get('scope')=='archived_media_versions' and all(type(media.get(k)) is int and 0<=media[k]<=1000000000 for k in ('verified','pending','excluded_by_user')):
        result.update(media_count=media['verified'],media_pending=media['pending'],media_excluded_by_user=media['excluded_by_user'],media_status='verified_subset' if media['pending']==0 and media['excluded_by_user']==0 else 'partial',media_scope='media_only',media_observed_at=stamp,media_stale=age.total_seconds()>3600,media_verified_bytes=None)
    if isinstance(archive,dict) and archive.get('scope')=='historical_verified_chat_sources' and type(archive.get('verified')) is int and 0<=archive['verified']<=1000000000 and archive.get('pending') is None:
        result.update(archive_count=archive['verified'],archive_status='historical_verified',archive_scope=archive['scope'],archive_observed_at=stamp,archive_stale=age.total_seconds()>3600,archive_pending=None)
    return result

def join_ingest(preservation,record,identity,now_time=None):
    if not isinstance(record,dict) or not isinstance(identity,dict) or not isinstance(identity.get('serial'),str): return preservation
    if record.get('identity_sha256')!=hashlib.sha256(identity['serial'].encode()).hexdigest() or record.get('scope')!='media_only': return preservation
    counts=[record.get(k) for k in ('verified','historical_verified','pending','examined','new_verified','duplicate_verified')]
    if any(type(x) is not int or not 0<=x<=1000000000 for x in counts): return preservation
    verified,historical,pending,examined,new,duplicate=counts
    if verified>examined or new+duplicate!=verified or verified+historical>1000000000: return preservation
    skipped=record.get('excluded_by_user',0)
    if type(skipped) is not int or not 0<=skipped<=1000000000: return preservation
    stamp=record.get('updated_at')
    try:
        parsed=datetime.datetime.fromisoformat(stamp.replace('Z','+00:00'))
        if parsed.tzinfo is None: return preservation
        age=(now_time or datetime.datetime.now(datetime.timezone.utc))-parsed
        if age.total_seconds() < -60: return preservation
    except (ValueError,TypeError,AttributeError,OverflowError): return preservation
    result=copy.deepcopy(preservation) if isinstance(preservation,dict) else empty_preservation()
    result.update(media_count=verified+historical,media_status='verified_subset' if pending==0 and skipped==0 else 'partial',
        media_pending=pending,media_scope='media_only',media_observed_at=stamp,media_stale=age.total_seconds()>3600,
        media_verified_bytes=None,media_excluded_by_user=skipped)
    return result

def worker_evidence(status,previous,stamp):
    run=status.get('workerRunId'); blocks=status.get('workerObservedBlocks')
    if status.get('worker') is not True or type(status.get('workerClients')) is not int or status['workerClients']!=1: return None
    if not isinstance(run,str): return None
    try: run=str(uuid.UUID(run))
    except (ValueError,AttributeError): return None
    valid_blocks=isinstance(blocks,list) and len(blocks)<=4096 and all(type(x) is int and 0<=x<=65535 for x in blocks) and len(set(blocks))==len(blocks)
    version=status.get('workerComputeProofVersion'); count=status.get('workerComputeSuccessCount')
    if version is not None or count is not None:
        if type(version) is not int or version!=1 or type(count) is not int or not 0<count<=2**53-1: return None
        if blocks is not None and not valid_blocks: return None
        kind='rpc_graph_success'; blocks=sorted(blocks) if blocks is not None else []
    else:
        if not valid_blocks or not blocks: return None
        kind='repack_observed'; blocks=sorted(blocks); count=None
    seen=time.monotonic()
    same=bool(previous and previous.get('run')==run and previous.get('kind','repack_observed')==kind and 0<=seen-previous.get('seen',0)<=30)
    if same and kind=='rpc_graph_success' and (type(previous.get('graph_success_count')) is not int or count<previous['graph_success_count']): return None
    return {'run':run,'blocks':blocks,'kind':kind,'graph_success_count':count,'seen':seen,'observed_at':stamp,'confirmed':same}

def cluster_snapshot(devices,private,aggregate):
    cluster={'state':'unknown','model':None,'coordinator_device_id':None,'assignments':[],
        'fit':{'status':'unknown','reasons':['model_requirements_unknown'],'estimated_required_bytes':None,'available_budget_bytes':aggregate.get('usable_bytes')},
        'model_profile':{'status':'unknown','model_id':None,'size_bytes':None,'sha256':None,'layers':None,'verification':None},
        'live_tokens_per_second':metric(),'last_request_tokens_per_second':metric(),
        'evidence':{'plan_id':None,'plan_generated_at':None,'runtime_confirmed_at':None,'runtime_stale':True,'detail':None}}
    observed_names={d['metrics']['loaded_model']['value'] for d in devices if not d.get('_pooled') and d['state']=='online' and private[d['id']].get('verified') and not d['metrics']['loaded_model']['stale'] and d['metrics']['loaded_model']['value'] is not None}
    if len(observed_names)==1:
        profile=PROFILE_CACHE.get(next(iter(observed_names)))
        if profile:
            cluster['model_profile']={'status':'catalog_available','model_id':profile['id'],'size_bytes':profile['size_bytes'],'sha256':profile['sha256'],'layers':profile['layers'],'verification':'catalog_only'}
            cluster['fit']['reasons']=['plan_or_runtime_fit_unverified']
    heads=[d for d in devices if not d.get('_pooled') and d.get('_rpc') is not None and d['state']=='online' and private[d['id']].get('verified') and not d['metrics']['loaded_model']['stale'] and d['metrics']['loaded_model']['value'] is not None]
    if len(heads)!=1:
        cluster['evidence']['detail']='coordinator_unverified' if not heads else 'multiple_coordinators'
        return cluster
    d=heads[0]; name=d['id']; rpc=d['_rpc']; cluster['coordinator_device_id']=name
    cluster['model']={'name':d['metrics']['loaded_model']['value'],'sha256':None,'quant':None,'size_bytes':None,'context_tokens':None}
    cluster['assignments'].append({'device_id':name,'role':'coordinator','planned_layers':None,'observed':'confirmed','observed_layers':None,'observed_at':d.get('_rpc_at'),'estimated_bytes':None})
    cluster['live_tokens_per_second']=copy.deepcopy(d['metrics']['live_tokens_per_second'])
    cluster['last_request_tokens_per_second']=copy.deepcopy(d['metrics']['last_request_tokens_per_second'])
    cluster['evidence']['runtime_confirmed_at']=d.get('_rpc_at')
    cluster['evidence']['runtime_stale']=d.get('_generation_fresh') is not True
    unresolved=False; configured=set()
    for endpoint in rpc:
        address,port=endpoint.rsplit(':',1)
        if ipaddress.ip_address(address).is_loopback: continue
        matches=[n for n,p in private.items() if p.get('verified') and address in p.get('addresses',[]) and p.get('ports',{}).get('rpc')==int(port)]
        if len(matches)!=1: unresolved=True; continue
        if matches[0]!=name: configured.add(matches[0])
    confirmed_count=0
    for worker in sorted(configured):
        device=next((x for x in devices if x['id']==worker),None)
        proof=device.get('_worker_evidence') if device else None
        valid=bool(device and device['state']=='online' and device['connectivity']['distai']=='online' and private[worker].get('eligible') and proof and proof.get('confirmed') and 0<=time.monotonic()-proof['seen']<=30)
        if valid: confirmed_count+=1
        cluster['assignments'].append({'device_id':worker,'role':'worker','planned_layers':None,'observed':'confirmed' if valid else 'configured','observed_layers':proof['blocks'] if valid else None,'proof_kind':proof.get('kind','repack_observed') if valid else None,'layer_evidence_kind':'repack_observed' if valid and proof['blocks'] else None,'graph_success_count':proof.get('graph_success_count') if valid else None,'observed_at':proof['observed_at'] if valid else None,'estimated_bytes':None})
    if unresolved: cluster['evidence']['detail']='rpc_membership_unresolved'
    elif confirmed_count and confirmed_count==len(configured): cluster['evidence']['detail']='rpc_and_worker_evidence_correlated'
    elif configured: cluster['evidence']['detail']='rpc_configured_participation_unconfirmed'
    elif d.get('_generation_fresh') is True: cluster['evidence']['detail']='single_device_runtime_confirmed'
    elif d.get('_generation_carried') is True: cluster['evidence']['detail']='single_device_runtime_last_confirmed'
    else: cluster['evidence']['detail']='single_device_runtime_stale'
    single=not unresolved and not configured and (d.get('_generation_fresh') is True or d.get('_generation_carried') is True)
    cluster['state']='degraded' if confirmed_count and (unresolved or confirmed_count<len(configured)) else ('active' if confirmed_count or single else 'unknown')
    return cluster

def attach_runtime(devices,cluster):
    assignments={x['device_id']:x for x in cluster.get('assignments',[]) if x.get('observed')=='confirmed'}
    head=next((x for x in devices if x['id']==cluster.get('coordinator_device_id')),None)
    processing=head.get('_processing') if head else None
    model=cluster.get('model'); model_name=model.get('name') if isinstance(model,dict) else None
    for d in devices:
        status=d.get('_status_info') or {}; assignment=assignments.get(d['id'])
        role=assignment.get('role') if assignment else ('worker' if status.get('worker_ready') is True and status.get('coordinator') is False else 'unknown')
        assigned=model_name if assignment and model_name else None
        activity='busy' if processing and processing['value']>0 else ('idle' if processing and processing['value']==0 else 'unknown')
        d['runtime']={'role':role,'worker_ready':status.get('worker_ready'),'coordinator':status.get('coordinator'),
            'assigned_model':assigned,'inference_state':activity if assignment else 'unknown',
            'observed_at':processing['observed_at'] if assignment and processing else status.get('observed_at'),
            'source':'coordinator:/metrics' if assignment and processing else ('distai:/status' if status else None),'stale':bool(assignment and cluster.get('evidence',{}).get('runtime_stale',True))}

def pool_memory(totals,available,reserve):
    total=sum(x['value'] for x in totals) if totals and all(x['value'] is not None and not x['stale'] for x in totals) else None
    free=sum(x['value'] for x in available) if available and all(x['value'] is not None and not x['stale'] for x in available) else None
    usable=sum(max(0,x['value']-reserve) for x in available) if free is not None else None
    ceiling=sum(max(0,x['value']-reserve) for x in totals) if total is not None else None
    return total,free,usable,ceiling

def planner_policy_budget(devices,eligible,cluster):
    if CORE is None or not hasattr(CORE,'node_budget_bytes'): return None,None
    coordinator=None
    if isinstance(cluster,dict) and cluster.get('evidence',{}).get('runtime_stale') is False:
        candidate=cluster.get('coordinator_device_id')
        if any(a.get('device_id')==candidate and a.get('role')=='coordinator' and a.get('observed')=='confirmed' for a in cluster.get('assignments',[]) if isinstance(a,dict)):
            coordinator=candidate
    values=[]
    for device in eligible:
        available=device['metrics']['memory_available_bytes']
        if available['value'] is None or available['stale']: return None,None
        values.append(max(0,CORE.node_budget_bytes(available['value'],device['id']==coordinator)))
    return sum(values) if values else None,('active_coordinator' if coordinator else 'conservative_workers')

def excluded_devices(devices,private,eligible):
    included={d['id'] for d in eligible}; result=[]
    for d in devices:
        name=d['id']
        if name in included: continue
        state=d['state']
        if d['connectivity']['adb']=='suspended': reason='suspended'
        elif state in ('pending','offline','thermal_hold'): reason=state
        elif private[name]['eligibility_known']: reason='inactive'
        else: reason='eligibility_unknown'
        result.append({'device_id':name,'reason':reason})
    return result

def internal_storage_snapshot(devices):
    included=[]; excluded=[]
    for device in devices:
        name=device['id']; metrics=device['metrics']
        if device['state']!='online':
            excluded.append({'device_id':name,'reason':device['state'] if device['state'] in ('offline','pending','thermal_hold') else 'inactive'})
            continue
        total,used,available=(metrics[key] for key in ('storage_total_bytes','storage_used_bytes','storage_available_bytes'))
        if any(value['value'] is None for value in (total,used,available)):
            excluded.append({'device_id':name,'reason':'unavailable'}); continue
        if any(value['stale'] for value in (total,used,available)):
            excluded.append({'device_id':name,'reason':'stale'}); continue
        included.append((name,total,used,available))
    # Pending placeholders are not enrolled devices; every other exclusion
    # makes a fleet total incomplete even though it is not counted as active.
    complete=bool(included) and not any(item['reason']!='pending' for item in excluded)
    return {'total_bytes':sum(item[1]['value'] for item in included) if included else None,
        'used_bytes':sum(item[2]['value'] for item in included) if included else None,
        'available_bytes':sum(item[3]['value'] for item in included) if included else None,
        'observed_at':min((item[1]['observed_at'] for item in included),default=None),
        'stale':False,'included_device_ids':[item[0] for item in included],
        'partial':not complete,'excluded':excluded,'source':'adb:df -k /data; internal flash only'}

def cpu_ticks(text):
    m=re.match(r'^cpu\s+((?:\d+\s+){7}\d+)(?:\s|$)',text)
    if not m: return None
    f=[int(x) for x in m.group(1).split()]
    return (sum(f),f[3]+f[4])

def cpu_rate(previous,current):
    if not previous or not current: return None
    total=current[0]-previous[0]; idle=current[1]-previous[1]
    if total<=0 or idle<0 or idle>total: return None
    return (total-idle)*100/total

def device_bench(value):
    # DistAI's self-benchmark: memory throughput (GB/s) and compute (GFLOPS) of the phone.
    if not isinstance(value,dict): return None
    out={}
    for key in ('gbps','gflops'):
        number=value.get(key)
        if type(number) in (int,float) and math.isfinite(number) and 0<number<1e6: out[key]=float(number)
    return out or None

def cpu_core_ticks(text):
    # Per-core counters from the same /proc/stat read as the total; no extra device call.
    cores=[]
    for m in re.finditer(r'(?m)^cpu(\d+)\s+((?:\d+\s+){7}\d+)(?:\s|$)',text):
        f=[int(x) for x in m.group(2).split()]; cores.append((int(m.group(1)),sum(f),f[3]+f[4]))
    return sorted(cores) if 0<len(cores)<=64 and len({c[0] for c in cores})==len(cores) else None

def cpu_core_rates(previous,current):
    # Only for an unchanged set of online cores; a core without elapsed ticks did no work.
    if not previous or not current or [c[0] for c in previous]!=[c[0] for c in current]: return None
    rates=[]
    for (_,total0,idle0),(_,total1,idle1) in zip(previous,current):
        total=total1-total0; idle=idle1-idle0
        if total<0 or idle<0 or idle>total: return None
        rates.append((total-idle)*100/total if total else 0.0)
    return rates

def parse_prometheus(text):
    out={}
    for key in ('tokens_predicted_total','requests_processing','requests_deferred'):
        m=re.search(r'(?m)^llamacpp:'+key+r'\s+([0-9]+(?:\.[0-9]+)?)\s*$',text)
        if m: out[key]=float(m.group(1))
    return out

def coordinator_command(transport,model):
    listing=adb_run(transport,'run-as','com.distai.app','ps','-A','-o','PID,NAME')
    pids=[int(m.group(1)) for m in re.finditer(r'(?m)^\s*(\d+)\s+libllamaserver_[A-Za-z0-9_]+\.so\s*$',listing)]
    if len(pids)!=1: raise ValueError('coordinator process ambiguous')
    cmd=adb_run(transport,'run-as','com.distai.app','cat',f'/proc/{pids[0]}/cmdline').split('\0')
    if not cmd or not re.search(r'/libllamaserver_[A-Za-z0-9_]+\.so$',cmd[0]): raise ValueError('coordinator identity mismatch')
    if cmd.count('-m')!=1 or cmd.index('-m')+1>=len(cmd) or cmd[cmd.index('-m')+1]!=model: raise ValueError('coordinator model mismatch')
    return cmd

def coordinator_generation_hash(transport,model):
    return runtime_identity_hash(coordinator_generation_identity(transport,model))
def coordinator_generation_identity(transport,model):
    listing=adb_run(transport,'run-as','com.distai.app','ps','-A','-o','PID,NAME')
    pids=[int(x) for x in re.findall(r'(?m)^\s*(\d+)\s+libllamaserver_[A-Za-z0-9_]+\.so\s*$',listing)]
    if len(pids)!=1: raise ValueError('runtime_identity_unknown')
    pid=pids[0]
    def ticks():
        text=adb_run(transport,'run-as','com.distai.app','cat',f'/proc/{pid}/stat')
        if ')' not in text: raise ValueError('runtime_identity_unknown')
        fields=text.rsplit(')',1)[1].strip().split()
        if len(fields)<=19 or not fields[19].isdigit(): raise ValueError('runtime_identity_unknown')
        return int(fields[19])
    start=ticks(); raw=adb_run(transport,'run-as','com.distai.app','cat',f'/proc/{pid}/cmdline')
    boot=adb_run(transport,'cat','/proc/sys/kernel/random/boot_id').strip().lower()
    if not re.fullmatch(r'[0-9a-f-]{36}',boot) or raw.split('\0')!=coordinator_command(transport,model) or ticks()!=start: raise ValueError('runtime_identity_changed')
    return {'pid':pid,'start_ticks':start,'boot_id':boot,'cmd_sha256':hashlib.sha256(raw.encode('utf8')).hexdigest()}
def runtime_identity_hash(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True,separators=(',',':')).encode()).hexdigest()
def coordinator_generation_unchanged(transport,identity):
    # One bounded read re-validates an already verified native process between
    # detailed samples. A live Linux process keeps its pid, start time and boot
    # id, and the command line its RPC membership and hash were read from, so a
    # match proves the same generation without repeating the full inspection.
    # True: same process. False: that process is gone or replaced. Any transport
    # or parse failure raises and must be treated as unknown, never as a match.
    pid=identity['pid']; start=identity['start_ticks']; boot=identity['boot_id']
    if type(pid) is not int or type(start) is not int or not isinstance(boot,str) or pid<1: raise ValueError('runtime_identity_unknown')
    probe=f"run-as com.distai.app sh -c 'if [ -r /proc/{pid}/stat ]; then cat /proc/{pid}/stat; else echo ABSENT; fi'; cat /proc/sys/kernel/random/boot_id"
    lines=[x.strip() for x in adb_run(transport,probe).splitlines() if x.strip()]
    if len(lines)!=2 or not re.fullmatch(r'[0-9a-f-]{36}',lines[1].lower()): raise ValueError('runtime_identity_unknown')
    if lines[1].lower()!=boot or lines[0]=='ABSENT': return False
    match=re.fullmatch(r'(\d+) \((.*)\) (.*)',lines[0])
    if not match: raise ValueError('runtime_identity_unknown')
    fields=match.group(3).split()
    if len(fields)<=19 or not fields[19].isdigit(): raise ValueError('runtime_identity_unknown')
    return int(match.group(1))==pid and match.group(2).startswith('libllamaserver_') and int(fields[19])==start
def observe_coordinator_runtime(d,transport,model,stamp):
    try: d['_rpc']=rpc_addresses(coordinator_command(transport,model)); d['_rpc_at']=stamp
    except (OSError,ValueError,IndexError,subprocess.SubprocessError): pass
    try:
        identity=coordinator_generation_identity(transport,model)
        d['_generation_hash']=runtime_identity_hash(identity); d['_generation_identity']=identity; d['_generation_model']=model; d['_generation_fresh']=True
    except (OSError,ValueError,IndexError,subprocess.SubprocessError): pass

def rpc_addresses(cmd):
    if cmd.count('--rpc')==0:
        if any(x.startswith('--rpc=') for x in cmd): raise ValueError('unsupported rpc option')
        return []
    if cmd.count('--rpc')!=1 or any(x.startswith('--rpc=') for x in cmd): raise ValueError('ambiguous rpc option')
    i=cmd.index('--rpc')
    if i+1>=len(cmd) or not cmd[i+1]: raise ValueError('missing rpc endpoints')
    result=[]
    for endpoint in cmd[i+1].split(','):
        host,port=endpoint.rsplit(':',1)
        ip=ipaddress.ip_address(host)
        if ip.version!=4 or not port.isdecimal() or not 1024<=int(port)<=65535 or int(port)==8081 or not (ip.is_loopback or private_ip(ip)): raise ValueError('invalid rpc endpoint')
        result.append(str(ip)+':'+str(int(port)))
    if len(result)>32: raise ValueError('too many rpc endpoints')
    return result

def device_addresses(transport):
    result=[]
    text=adb_run(transport,'ip','-o','-4','addr','show')
    for iface,addr in re.findall(r'(?m)^\d+:\s+(\S+)\s+inet\s+(\d+\.\d+\.\d+\.\d+)/\d+',text):
        if iface=='wlan0' or re.fullmatch(r'tun\d+',iface):
            ip=ipaddress.ip_address(addr)
            if private_ip(ip): result.append(str(ip))
    return result

def resolve_members(head,addresses,private):
    members={head}
    for endpoint in addresses:
        address,port=endpoint.rsplit(':',1)
        if ipaddress.ip_address(address).is_loopback:
            if private[head].get('ports',{}).get('rpc')!=int(port): raise ValueError('unknown local rpc')
            continue
        matches=[name for name,p in private.items() if p.get('verified') and address in p.get('addresses',[]) and p.get('ports',{}).get('rpc')==int(port)]
        if len(matches)!=1: raise ValueError('unknown rpc member')
        members.add(matches[0])
    return members

def claim_members(head,head_model,private):
    p=private[head]; transport=p['transport']; serial=p['identity']['serial']
    with REG.device_lock(serial,timeout=3):
        if REG.lease(serial): raise ValueError('busy')
        if physical_identity(Adb(timeout=3),transport)!=p['identity'] or read_device_ports(transport)!=p.get('ports'): raise ValueError('identity or ports changed')
        addresses=rpc_addresses(coordinator_command(transport,head_model))
    members=resolve_members(head,addresses,private)
    entries=[]
    for name in members:
        item=private.get(name)
        if not item or not item.get('verified') or not item.get('identity',{}).get('serial'): raise ValueError('member unverified')
        entries.append((item['identity']['serial'],name,item))
    entries.sort(key=lambda x:x[0])
    if len({x[0] for x in entries})!=len(entries): raise ValueError('duplicate identity')
    claimed=[]
    with contextlib.ExitStack() as stack:
        for serial,name,item in entries: stack.enter_context(REG.device_lock(serial,timeout=3))
        current=REG.read()
        for serial,name,item in entries:
            if REG.lease(serial): raise ValueError('busy')
            transport=item['transport']; ident=item['identity']
            if current.get(name)!=transport or REG.device_identity(name)!=ident or physical_identity(Adb(timeout=3),transport)!=ident: raise ValueError('identity changed')
            ports=read_device_ports(transport)
            if ports!=item.get('ports'): raise ValueError('ports changed')
            live_addresses=device_addresses(transport)
            if not set(item.get('addresses',[])).intersection(live_addresses): raise ValueError('address changed')
            t=thermal(adb_run(transport,'dumpsys','thermalservice'))
            host=transport.rsplit(':',1)[0]; status=getjson(f'http://{host}:{ports["status"]}/status')
            if not worker_thermal_allowed(transport,status,t,allow_legacy_worker=name!=head) or status.get('worker') is not True: raise ValueError('member unavailable')
            if name==head:
                props=getjson(f'http://{host}:{ports["api"]}/props')
                if status.get('apiReady') is not True or props.get('model_alias')!=head_model or props.get('is_sleeping') is not False: raise ValueError('head unavailable')
                if rpc_addresses(coordinator_command(transport,head_model))!=addresses: raise ValueError('membership changed')
                generation_hash=coordinator_generation_hash(transport,head_model)
            item['_live_addresses']=live_addresses
        for endpoint in addresses:
            address,port=endpoint.rsplit(':',1)
            if ipaddress.ip_address(address).is_loopback: continue
            if len([item for _,_,item in entries if address in item['_live_addresses'] and item['ports']['rpc']==int(port)])!=1: raise ValueError('membership changed')
        try:
            for serial,name,item in entries:
                lease=REG.claim(serial,'dashboard-chat',180,uncertain_reason='inference_completion_unconfirmed')
                claimed.append((serial,lease['token']))
        except Exception:
            for serial,token in reversed(claimed):
                REG.release(serial,'dashboard-chat',token)
            raise
    return claimed, {'transport':private[head]['transport'],'identity':copy.deepcopy(private[head]['identity']),'ports':copy.deepcopy(private[head]['ports']),'model':head_model,'topology_hash':topology_digest(addresses),'generation_hash':generation_hash}

def release_claims(claims):
    for serial,token in claims:
        try:
            with REG.device_lock(serial,timeout=3): REG.release(serial,'dashboard-chat',token)
        except (OSError,ValueError,TimeoutError): pass

CHAT_COOL_WAIT=30; CHAT_COOL_STEP=3
def borrow_when_cool(name):
    # Right after an answer a phone can report itself severely warm for some seconds (OnePlus 8 Pro: about
    # 15 s at 35 degrees battery temperature, measured 04.12.2026). The admission check refuses a request in
    # that state. Wait for it to clear instead of failing the next request; the check itself stays as it is.
    deadline=time.monotonic()+CHAT_COOL_WAIT
    while True:
        try: return CONTROL.borrow_chat(name)
        except ValueError as exc:
            if str(exc)!='thermal_hold' or time.monotonic()>=deadline: raise
        time.sleep(CHAT_COOL_STEP)
def idle_confirmed(host,api_port=8080):
    deadline=time.monotonic()+10; consecutive=0
    try:
        while True:
            remaining=deadline-time.monotonic()
            if remaining<=0: return False
            with phone_open(f'http://{host}:{api_port}/metrics',timeout=min(2,remaining)) as r:
                v=parse_prometheus(r.read(65536).decode('utf-8','replace'))
            processing=v.get('requests_processing'); deferred=v.get('requests_deferred')
            if processing is None or deferred is None: return False
            consecutive=consecutive+1 if processing==0 and deferred==0 else 0
            if consecutive>=3: return True
            remaining=deadline-time.monotonic()
            if remaining<=0: return False
            time.sleep(min(1,remaining))
    except (OSError,ValueError,urllib.error.URLError): return False

def settle_claims(claims,complete,accepted,host,api_port=8080):
    if claims and (complete or (accepted and idle_confirmed(host,api_port))):
        release_claims(claims); return True
    return False

def iter_sse_lines(upstream):
    total=0
    while True:
        line=upstream.readline(65537)
        if len(line)>65536: raise ValueError('oversized event line')
        if not line: return
        total+=len(line)
        if total>1048576: raise ValueError('oversized response')
        yield line

def percentile95(values):
    if not values: return None
    ordered=sorted(values); return ordered[min(len(ordered)-1,math.ceil(len(ordered)*.95)-1)]

def cache_probe_sse(upstream,started,deadline,context_tokens):
    """Read one fixed llama.cpp completion stream without retaining generated text."""
    first_token=first_visible=None; previous=None; chunk_latencies=[]; token_ids=[]; token_times=[]; exact_ids=True; terminal=None; quality=hashlib.sha256(); progress_total=progress_cache=None; output_started=False
    for line in iter_sse_lines(upstream):
        now=time.monotonic()
        if now>deadline: raise TimeoutError()
        if not line.startswith(b'data: '): continue
        raw=line[6:].strip()
        if raw==b'[DONE]': continue
        event=json.loads(raw)
        if not isinstance(event,dict): raise ValueError('invalid_sse_event')
        if terminal is not None or event.get('error') or event.get('truncated') is True: raise ValueError('invalid_sse_terminal')
        is_terminal=event.get('stop') is True
        if 'progress' in event: raise ValueError('invalid_cache_progress')
        progress=event.get('prompt_progress')
        if progress is not None:
            if is_terminal or event.get('stop') is not False or output_started or not isinstance(progress,dict) or set(progress)-{'total','cache','processed','time_ms'} or type(progress.get('total')) is not int or type(progress.get('cache')) is not int or type(progress.get('processed')) is not int or progress['total']<=0 or progress['cache']<0 or progress['processed']<0 or progress['cache']>progress['processed'] or progress['processed']>progress['total'] or event.get('tokens')!=[0] or event.get('content')!='' or event.get('tokens_predicted')!=0 or type(event.get('index')) is not int or type(event.get('id_slot')) is not int or type(event.get('tokens_evaluated')) is not int or event['tokens_evaluated']!=progress['total']: raise ValueError('invalid_cache_progress')
            if progress_total is None: progress_total,progress_cache=progress['total'],progress['cache']
            elif progress['total']!=progress_total or progress['cache']!=progress_cache: raise ValueError('inconsistent_cache_progress')
            continue
        if previous is not None: chunk_latencies.append((now-previous)*1000)
        previous=now
        ids=event.get('tokens')
        if not is_terminal and ids is not None:
            output_started=True
            if not isinstance(ids,list) or len(ids)!=1 or type(ids[0]) is not int: exact_ids=False
            else:
                token_ids.append(ids[0]); token_times.append(now)
                if first_token is None: first_token=(now-started)*1000
        elif not is_terminal and isinstance(event.get('content'),str): output_started=True; exact_ids=False
        content=event.get('content')
        if isinstance(content,str):
            quality.update(content.encode('utf8'))
            if content.strip() and first_visible is None: first_visible=(now-started)*1000
        if is_terminal: terminal=event
    if terminal is None: raise ValueError('missing_terminal_stop')
    timings=terminal.get('timings')
    if not isinstance(timings,dict) or type(timings.get('predicted_n')) is not int or timings.get('predicted_n')!=128: raise ValueError('missing_terminal_timings')
    prompt_ms=timings.get('prompt_ms'); decode_ms=timings.get('predicted_ms')
    if type(prompt_ms) not in (int,float) or type(decode_ms) not in (int,float) or not math.isfinite(prompt_ms) or not math.isfinite(decode_ms) or prompt_ms<0 or decode_ms<=0: raise ValueError('invalid_terminal_timings')
    if len(token_ids)!=128: exact_ids=False
    resident=terminal.get('tokens_cached'); evaluated=terminal.get('tokens_evaluated')
    if progress_total is None or progress_cache is None or type(resident) is not int or resident<0 or type(evaluated) is not int or evaluated<=0 or evaluated!=progress_total or progress_cache>evaluated: raise ValueError('missing_or_invalid_cache_counters')
    if evaluated+128>context_tokens: raise ValueError('context_overflow')
    return {'output_tokens':128,'ttft_first_token_ms':first_token,'ttft_first_visible_text_ms':first_visible,
        'inter_token_p95_ms':percentile95([(right-left)*1000 for left,right in zip(token_times,token_times[1:])]) if exact_ids else None,
        'sse_chunk_p95_ms':percentile95(chunk_latencies),'token_ids_exact':exact_ids,
        'prompt_reuse_tokens':progress_cache,'newly_processed_prompt_tokens':evaluated-progress_cache,'actual_prompt_total_tokens':evaluated,'kv_resident_tokens':resident,'prompt_ms':prompt_ms,'decode_ms':decode_ms,'quality_sha256':quality.hexdigest()}

def process_rss(transport,kind,model=None):
    listing=adb_run(transport,'run-as','com.distai.app','ps','-A','-o','PID,NAME')
    pids=[int(m.group(1)) for m in re.finditer(r'(?m)^\s*(\d+)\s+lib'+kind+r'_[A-Za-z0-9_]+\.so\s*$',listing)]
    if len(pids)!=1: raise ValueError('coordinator process ambiguous')
    pid=pids[0]
    cmd=adb_run(transport,'run-as','com.distai.app','cat',f'/proc/{pid}/cmdline').split('\0')
    if not cmd or not re.search(r'/lib'+kind+r'_[A-Za-z0-9_]+\.so$',cmd[0]): raise ValueError('process identity mismatch')
    if model is not None and ('-m' not in cmd or cmd[cmd.index('-m')+1]!=model): raise ValueError('model mismatch')
    status=adb_run(transport,'run-as','com.distai.app','cat',f'/proc/{pid}/status')
    lines=[line for line in status.splitlines() if re.match(r'^\s*VmRSS\s*:',line)]
    if len(lines)!=1: raise ValueError('invalid process memory')
    match=re.fullmatch(r'\s*VmRSS:\s*(\d+)\s+kB\s*',lines[0])
    if not match: raise ValueError('invalid process memory')
    rss=int(match.group(1))*1024
    if not 0<rss<=2**53: raise ValueError('invalid process memory')
    return rss

def adb_run(transport,*args,timeout=3):
    r=subprocess.run(['adb','-s',transport,'shell',*args],capture_output=True,timeout=timeout,check=True)
    if len(r.stdout)>262144: raise ValueError('oversized adb response')
    return r.stdout.decode('utf-8','replace')

def safe_adb_run(transport,*args):
    try: return adb_run(transport,*args)
    except (OSError,ValueError,subprocess.SubprocessError): return None

def display_state_text(transport):
    # Foldable display dumps can approach 1 MiB. Filter on the device so the
    # existing bounded transport receives only physical-panel/current-state data.
    command="set -o pipefail; dumpsys display | grep -E 'DisplayDeviceInfo\\{|^[[:space:]]*(mScreenState|Display State|Display Power: state|state)[[:space:]]*[=:][[:space:]]*(OFF|ON|DOZE(_SUSPEND)?)[[:space:]]*$'"
    try: return adb_run(transport,command,timeout=5)
    except (OSError,ValueError,subprocess.SubprocessError): return None

def battery_level(text):
    m=re.search(r'(?im)^\s*level:\s*(\d+)\s*$',text or '')
    if m and 0<=int(m.group(1))<=100: return int(m.group(1))
    return None

def thermal(text):
    m=re.search(r'(?im)^\s*(?:mStatus|Thermal Status)\s*[:=]\s*([0-6])\s*$',text)
    return int(m.group(1)) if m else None

def legacy_worker_guard(transport,stamp=None):
    """Fresh read only; legacy evidence is never cached for start/borrow."""
    sdk=safe_adb_run(transport,'getprop','ro.build.version.sdk')
    try: api=int((sdk or '').strip())
    except ValueError: api=None
    if type(api) is not int or not 1<=api<=28:
        return legacy_thermal.observe_legacy_worker_thermal(api_level=api,hardware_properties='',observed_at=stamp or now())
    model=safe_adb_run(transport,'getprop','ro.product.model')
    raw=safe_adb_run(transport,'dumpsys','hardware_properties')
    return legacy_thermal.observe_legacy_worker_thermal(api_level=api,hardware_properties=raw or '',observed_at=stamp or now(),allow_lg_h930_undefined_battery_throttle=(model or '').strip()=='LG-H930',device_model=(model or '').strip())

def worker_thermal_allowed(transport,status,thermal_status,allow_legacy_worker=False):
    if thermal_status is not None: return thermal_status<3
    if not allow_legacy_worker or not isinstance(status,dict) or status.get('worker') is not True or status.get('coordinator') is not False: return False
    return legacy_worker_guard(transport).admission_allowed

def screen_state(text):
    # Prefer actual internal panels, including a foldable's cover panel. A
    # virtual display being OFF must never mask a lit physical screen.
    panels=[line for line in (text or '').splitlines() if 'DisplayDeviceInfo{' in line and re.search(r'\btype (?:INTERNAL|BUILT_IN)\b',line)]
    if panels:
        states=[]
        for line in panels:
            requested=re.search(r'\bstate (OFF|ON|DOZE_SUSPEND|DOZE)\b',line)
            if not requested: return 'unknown'
            states.append(requested.group(1))
            if 'committedState' in line:
                committed=re.search(r'\bcommittedState (OFF|ON|DOZE_SUSPEND|DOZE)\b',line)
                if not committed: return 'unknown'
                states.append(committed.group(1))
        if 'ON' in states: return 'on'
        if any(value in ('DOZE','DOZE_SUSPEND') for value in states): return 'doze'
        return 'off'
    # Older OEM output without panel records remains an explicit-state fallback.
    values=re.findall(r'(?im)^\s*(?:mScreenState|Display State|Display Power: state|state)\s*[=:]\s*(OFF|ON|DOZE_SUSPEND|DOZE)\s*$',text or '')
    if not values: return 'unknown'
    mapped={'OFF':'off','ON':'on','DOZE':'doze','DOZE_SUSPEND':'doze'}
    result={mapped[v.upper()] for v in values}
    return result.pop() if len(result)==1 else 'unknown'

def sample_managed_telemetry(control):
    records=[]; head=control.load_active_plan().get('coordinator_device_id')
    for serial,name,transport,identity,token in control._current_claims():
        with REG.device_lock(serial,timeout=3):
            REG.require_lease(serial,control.data['actor'],token)
            if REG.read().get(name)!=transport or REG.device_identity(name)!=identity or physical_identity(Adb(timeout=3),transport)!=identity: raise ValueError('identity_changed')
            ports=read_device_ports(transport)
            if ports!=control.data['bindings'][name]['ports']: raise ValueError('ports_changed')
            thermal_text=safe_adb_run(transport,'dumpsys','thermalservice')
            power=display_state_text(transport)
            battery=safe_adb_run(transport,'dumpsys','battery')
            t=thermal(thermal_text) if thermal_text else None
            guard=None
            if t is None and name!=head:
                guard=legacy_worker_guard(transport)
            pct=battery_level(battery)
            temp=None
            if battery:
                match=re.search(r'(?im)^\s*temperature:\s*(-?\d+)\s*$',battery)
                if match and -200<=int(match.group(1))<=1000: temp=int(match.group(1))/10
            row={'device_id':name,'screen_state':screen_state(power),'thermal_status':t,'battery_percent':pct,'temperature_c':temp,'observed_at':now(),'source':'adb:dumpsys display/thermalservice/battery'}
            if guard is not None: row['thermal_guard']=legacy_thermal.public_observation(guard)
            records.append(row)
    return records

def managed_lease_binding(name,transport,identity,lease):
    if not CONTROL or not isinstance(lease,dict): return None
    data=CONTROL.data; actor=data.get('actor'); bindings=data.get('bindings'); ids=data.get('ids'); hashes=data.get('lease_hashes')
    if not isinstance(bindings,dict) or not isinstance(ids,list) or not isinstance(hashes,dict): return None
    binding=bindings.get(name); expected=hashes.get(name)
    if data.get('state') not in ('starting','active') or not isinstance(actor,str) or not actor.startswith('dashboard-cluster-') or lease.get('actor')!=actor or lease.get('uncertain') is not True or lease.get('reason')!='cluster_runtime_ownership' or not isinstance(lease.get('token'),str) or not lease['token'] or name not in ids or not isinstance(expected,str): return None
    if not hmac.compare_digest(expected,hashlib.sha256(lease['token'].encode()).hexdigest()): return None
    if not isinstance(binding,dict) or {k:binding.get(k) for k in ('serial','model','transport')}!={'serial':identity.get('serial'),'model':identity.get('model'),'transport':transport}: return None
    try:
        ports=parse_device_ports(json.dumps(binding['ports']))
        REG.require_lease(identity['serial'],actor,lease['token'])
    except (ValueError,TypeError,KeyError): return None
    return {'state':data['state'],'actor':actor,'ports':ports}

def carry_suspended_observations(device,old):
    if old:
        for key in ('_verified_at','_addresses','_ports','_cpu','_rpc','_rpc_at','_generation_hash','_worker_evidence'):
            if key in old: device[key]=copy.deepcopy(old[key])
    device['_resume_detail']=True

def passive_preservation_status(host,old):
    """Read only the already-bound status endpoint while preservation owns ADB."""
    try:
        ports=parse_device_ports(json.dumps(old.get('_ports'),separators=(',',':')))
        status_port=ports['status']; status=getjson(f'http://{host}:{status_port}/status')
        modern=(('rpcPort','rpc'),('statusPort','status'),('apiPort','api'),('benchPort','bench'))
        if all(key in status for key,_ in modern):
            if any(type(status.get(key)) is not int or status[key]!=ports[target] for key,target in modern): return None
        elif all(key not in status for key in ('rpcPort','statusPort','benchPort')):
            if type(status.get('apiPort')) is not int or status['apiPort']!=ports['api']: return None
        else: return None
        return status
    except (OSError,ValueError,TypeError,urllib.error.URLError): return None

def apply_passive_preservation_metrics(metrics,status,stamp):
    total,status_free=status.get('ram'),status.get('free')
    if type(total) is int and type(status_free) is int and 1<=total<=1048576 and 0<=status_free<=total:
        metrics['memory_total_bytes']=metric(total*1048576,'distai:/status ActivityManager totalMem',stamp)
        metrics['memory_available_bytes']=metric(status_free*1048576,'distai:/status ActivityManager availMem',stamp)
    battery=status.get('battery')
    if type(battery) is int and 0<=battery<=100: metrics['battery_percent']=metric(battery,'distai:/status',stamp)
    temp=status.get('tempC')
    if type(temp) in (int,float) and not isinstance(temp,bool) and __import__('math').isfinite(temp) and -50<=temp<=150:
        metrics['temperature_c']=metric(temp,'distai:/status',stamp)

def passive_preservation_lease(serial):
    """Read an atomically written preservation lease without claiming or expiring it."""
    try:
        path=REG.lease_path(serial)
        raw=path.read_bytes()
        if len(raw)>4096: return False
        lease=json.loads(raw)
        return isinstance(lease,dict) and lease.get('actor')=='phone-preservation' and lease.get('uncertain') is not True and isinstance(lease.get('expires'),(int,float)) and lease['expires']>time.time()
    except (OSError,ValueError,TypeError,json.JSONDecodeError): return False

def collect_one(item, old, detailed):
    name,transport,identity=item; stamp=now()
    identity_hash=hashlib.sha256(identity['serial'].encode()).hexdigest() if isinstance(identity,dict) and isinstance(identity.get('serial'),str) else None
    transport_hash=hashlib.sha256(transport.encode()).hexdigest() if isinstance(transport,str) else None
    friendly=old.get('display_name') if old and identity_hash and old.get('_display_identity')==identity_hash else None
    if not friendly and identity_hash:
        with NAME_LOCK: friendly=(NAME_CACHE.get(identity_hash) or {}).get('name')
    if not identity_hash or not transport_hash or not old or old.get('_identity_hash')!=identity_hash or old.get('_transport_hash')!=transport_hash: old=None
    # A prior ordinary maintenance lease intentionally suspended ADB. Once it
    # is gone, do not retain its metrics through the next basic collector tick.
    # A new/rebound identity receives the same full verification path.
    if old is None or old.get('_resume_detail'): detailed=True
    m={k:metric() for k in METRICS}
    if old:
        for k,v in old['metrics'].items():
            if k in m and v['value'] is not None: m[k]=dict(v,stale=True)
    d={'id':name,'display_name':name,'hardware_model':identity.get('model') if isinstance(identity,dict) else None,'state':'pending' if not transport else 'unknown','last_seen_at':old.get('last_seen_at') if old else None,'connectivity':{'adb':'unknown','distai':'unknown','llm':'unknown'},'metrics':m,'_observed_at':None,'reservation':{'state':'none','owner':None,'reason':None}}
    if identity_hash: d['_identity_hash']=identity_hash
    if transport_hash: d['_transport_hash']=transport_hash
    if safe_device_name(friendly):
        d['display_name']=friendly; d['_display_identity']=identity_hash
    private={'verified':False,'eligible':False,'eligibility_known':False,'transport':transport,'identity':identity,'model':None,'addresses':[],'ports':None}
    managed=None
    if not transport or not isinstance(identity,dict) or not identity.get('serial'): return d,private
    try:
        host,port=transport.rsplit(':',1); ip=ipaddress.ip_address(host)
        if not private_ip(ip) or not port.isdecimal() or not 1<=int(port)<=65535: return d,private
    except (ValueError,AttributeError): return d,private
    try:
        with lock(REG.root/'locks'/(__import__('hashlib').sha256(identity['serial'].encode()).hexdigest()+'.lock'),timeout=.01):
            lp=REG.lease_path(identity['serial'])
            if lp.exists():
                lease=json.loads(lp.read_text())
                if not isinstance(lease,dict) or not isinstance(lease.get('expires'),(int,float)) or lease.get('uncertain') is True or lease['expires']>time.time():
                    d['reservation']={'state':'uncertain' if lease.get('uncertain') is True else 'busy','owner':safe_label(lease.get('actor')),'reason':safe_label(lease.get('reason'))}
                    # A phone that carries one of the dashboard's own model copies stays observed like any other.
                    pooled=bool(POOL is not None and POOL.owns(name,identity['serial'],lease))
                    with MUTEX:
                        managed=managed_lease_binding(name,transport,identity,lease)
                        own_active=(lease.get('actor')=='dashboard-chat' and identity['serial'] in ACTIVE_CHATS) or bool(managed and managed['state']=='active') or pooled
                    if pooled: d['reservation']['state']='model_reserved'; d['_pooled']=True
                    if not own_active:
                        d['connectivity']={k:'suspended' for k in d['connectivity']}; carry_suspended_observations(d,old)
                        if lease.get('actor')=='phone-preservation' and lease.get('uncertain') is not True and old:
                            status=passive_preservation_status(host,old)
                            if status is not None:
                                apply_passive_preservation_metrics(m,status,stamp)
                                d['connectivity']['distai']='online'; d['last_seen_at']=stamp; d['_observed_at']=stamp
                        return d,private
                    if managed and managed['state']=='active':
                        d['reservation']['state']='model_reserved'
                        if not old or old.get('_resume_detail') or old.get('_ports')!=managed['ports']: detailed=True
            if detailed:
                observed=physical_identity(Adb(timeout=3),transport)
                if observed != identity: return d,private
                private['verified']=True; d['connectivity']['adb']='online'; d['last_seen_at']=stamp; d['_observed_at']=stamp
                label=display_device_name(transport,identity)
                if label:
                    d['display_name']=label; d['_display_identity']=identity_hash
                    with NAME_LOCK: changed=(NAME_CACHE.get(identity_hash) or {}).get('name')!=label
                    # Preserve a specific verified market name when a temporarily generic model code is observed.
                    generic=bool(identity.get('model') and label.casefold()==str(identity['model']).casefold() and NAME_CACHE.get(identity_hash))
                    if generic:
                        d['display_name']=NAME_CACHE[identity_hash]['name']
                    elif changed:
                        try: save_observed_name(identity_hash,label,stamp)
                        except (OSError,ValueError): pass
                try: private['ports']=read_device_ports(transport)
                except (OSError,ValueError,subprocess.SubprocessError): private['ports']=None
                if managed and (private['ports']!=managed['ports'] or not CONTROL or CONTROL.data.get('state')!='active' or CONTROL.data.get('actor')!=managed['actor']):
                    d['reservation']['state']='uncertain'; d['connectivity']={k:'suspended' for k in d['connectivity']}; carry_suspended_observations(d,old); return d,private
                d['_ports']=private['ports']
                try: private['addresses']=device_addresses(transport)
                except (OSError,ValueError,subprocess.SubprocessError): private['addresses']=[]
                d['_addresses']=private['addresses']
                stat=safe_adb_run(transport,'cat','/proc/stat')
                ticks=cpu_ticks(stat) if stat else None
                value=cpu_rate(old.get('_cpu') if old else None,ticks)
                if ticks: d['_cpu']=ticks
                if value is not None: m['cpu_percent']=metric(value,'adb:/proc/stat total CPU',stamp)
                elif ticks: m['cpu_percent']=metric()
                cores=cpu_core_ticks(stat) if stat else None
                if cores:
                    d['_cpu_cores']=cores
                    rates=cpu_core_rates(old.get('_cpu_cores') if old else None,cores)
                    if rates: d['_core_percent']=rates
                # How far the phone has capped its clock (heat): caps of all cores, then their hardware maxima.
                cap=phone_signals.clock_cap(safe_adb_run(transport,'cat /sys/devices/system/cpu/cpu*/cpufreq/scaling_max_freq /sys/devices/system/cpu/cpu*/cpufreq/cpuinfo_max_freq'))
                if cap: d['_clock_cap']=dict(cap,capped=phone_signals.is_capped(cap),observed_at=stamp)
                # Screen on and the cluster app in front? Android slows the app down otherwise (front_keeper).
                front=front_keeper.parse_front(safe_adb_run(transport,front_keeper.READ_COMMAND))
                if front: d['_front']=dict(front,observed_at=stamp)
                text=safe_adb_run(transport,'cat','/proc/meminfo') or ''
                vals={k:int(v)*1024 for k,v in re.findall(r'(?m)^(MemTotal|MemAvailable):\s+(\d+)\s+kB',text)}
                for key,sourcekey in [('memory_total_bytes','MemTotal'),('memory_available_bytes','MemAvailable')]:
                    if sourcekey in vals: m[key]=metric(vals[sourcekey],'adb:/proc/meminfo',stamp)
                if 'MemTotal' in vals and 'MemAvailable' in vals: m['memory_used_bytes']=metric(vals['MemTotal']-vals['MemAvailable'],'adb:/proc/meminfo',stamp)
                storage=data_filesystem(safe_adb_run(transport,'df','-k','/data'))
                if storage:
                    for key,value in zip(('storage_total_bytes','storage_used_bytes','storage_available_bytes'),storage): m[key]=metric(value,'adb:df -k /data',stamp)
                thermal_text=safe_adb_run(transport,'dumpsys','thermalservice')
                t=thermal(thermal_text) if thermal_text else None
                if t is not None: m['thermal_status']=metric(t,'adb:dumpsys thermalservice',stamp)
                else:
                    guard=legacy_worker_guard(transport,stamp)
                    if type(guard.api_level) is int and 1<=guard.api_level<=28:
                        d['thermal_guard']=legacy_thermal.public_observation(guard)
                        private['legacy_thermal_guard']=guard
                battery=battery_level(safe_adb_run(transport,'dumpsys','battery'))
                if battery is not None: m['battery_percent']=metric(battery,'adb:dumpsys battery',stamp)
                features=radio_features(transport,identity_hash)
                if features is not None: d['_features']=features
            elif old and old.get('_verified_at') and time.time()-old['_verified_at']<70:
                private['verified']=True; private['addresses']=old.get('_addresses',[]); d['_addresses']=private['addresses']
                private['ports']=old.get('_ports'); d['_ports']=private['ports']
                d['connectivity']['adb']=old['connectivity']['adb']
                if old.get('_cpu'): d['_cpu']=old['_cpu']
                for key in ('_cpu_cores','_core_percent','_features','_clock_cap','_front'):
                    if old.get(key) is not None: d[key]=old[key]
                for key in ('cpu_percent','memory_total_bytes','memory_available_bytes','memory_used_bytes','storage_total_bytes','storage_used_bytes','storage_available_bytes','thermal_status','battery_percent'):
                    if m[key]['value'] is not None and not old['metrics'][key]['stale']: m[key]['stale']=False
                if m['thermal_status']['value'] is None:
                    guard=legacy_worker_guard(transport,stamp)
                    if type(guard.api_level) is int and 1<=guard.api_level<=28:
                        d['thermal_guard']=legacy_thermal.public_observation(guard)
                        private['legacy_thermal_guard']=guard
            if private['verified']: d['_verified_at']=time.time() if detailed else old['_verified_at']
            if managed and (not CONTROL or CONTROL.data.get('state')!='active' or CONTROL.data.get('actor')!=managed['actor']):
                d['reservation']['state']='uncertain'; d['connectivity']={k:'suspended' for k in d['connectivity']}; carry_suspended_observations(d,old); return d,private
            if not private['verified'] or not private['ports']:
                if m['thermal_status']['value'] is not None and not m['thermal_status']['stale'] and m['thermal_status']['value']>=3: d['state']='thermal_hold'
                elif d['connectivity']['adb']=='online': d['state']='online'
                return d,private
            ports=private['ports']
            try:
                status=getjson(f'http://{host}:{ports["status"]}/status'); d['connectivity']['distai']='online'; d['last_seen_at']=stamp; d['_observed_at']=stamp
                for key,port_key in [('rpcPort','rpc'),('statusPort','status'),('apiPort','api'),('benchPort','bench')]:
                    if key in status and (type(status[key]) is not int or status[key]!=ports[port_key]): raise ValueError('port_status_mismatch')
                for key,sourcekey in [('temperature_c','tempC'),('battery_percent','battery')]:
                    v=status.get(sourcekey)
                    if isinstance(v,(int,float)) and not isinstance(v,bool) and __import__('math').isfinite(v): m[key]=metric(v,'distai:/status',stamp)
                d['_status_info']={'worker_ready':status.get('worker') if type(status.get('worker')) is bool else None,'coordinator':status.get('coordinator') if type(status.get('coordinator')) is bool else None,'can_coord':status.get('canCoord') if type(status.get('canCoord')) is bool else None,'observed_at':stamp,
                    'charging':status.get('charging') if type(status.get('charging')) is bool else None,
                    'replica':status.get('replica') if type(status.get('replica')) is bool else None,
                    'variant':status.get('variant') if status.get('variant') in ('v7','v8','v82','v86') else None,
                    'tuning':replica_pool.thread_tuning(status.get('coordinator_cpu_tuning')),
                    'bench':device_bench(status.get('bench')),
                    'models':[x for x in status['models'] if isinstance(x,str) and len(x)<=255][:64] if isinstance(status.get('models'),list) else None}
                d['_worker_evidence']=worker_evidence(status,old.get('_worker_evidence') if old else None,stamp)
                legacy=private.get('legacy_thermal_guard')
                legacy_ok=bool(legacy and legacy.admission_allowed and status.get('coordinator') is False)
                thermal_known=(m['thermal_status']['value'] is not None and not m['thermal_status']['stale']) or legacy_ok
                private['legacy_worker_only']=legacy_ok
                private['eligibility_known']=isinstance(status.get('worker'),bool) and private['verified'] and thermal_known
                private['eligible']=private['verified'] and status.get('worker') is True and thermal_known and (legacy_ok or m['thermal_status']['value']<3)
                holds=eligibility_holds(name,status)
                if holds: d['_holds']=holds; private['eligible']=False
            except (OSError,ValueError,urllib.error.URLError): d['connectivity']['distai']='offline'; status={}
            try:
                props=getjson(f'http://{host}:{ports["api"]}/props'); model=props.get('model_alias')
                if not isinstance(model,str) or not model or len(model)>1024 or props.get('is_sleeping') is not False: raise ValueError('model unavailable')
                private['model']=model; m['loaded_model']=metric(Path(model).name,'llm:/props',stamp)
                d['connectivity']['llm']='online'; d['last_seen_at']=stamp; d['_observed_at']=stamp
                # Copies are watched by the pool itself; the runtime proof below belongs to the one managed coordinator.
                if status.get('coordinator') is True and status.get('apiReady') is True and private['verified'] and not d.get('_pooled'):
                    if detailed: observe_coordinator_runtime(d,transport,model,stamp)
                    elif old and old.get('_rpc') is not None and old.get('_verified_at') and time.time()-old['_verified_at']<70:
                        # Basic ticks carry the last detailed reading only while it
                        # stays anchored to that detailed sample. The process identity
                        # is re-read each tick: a match keeps the runtime fresh, a
                        # definite change is re-inspected at once, and an inconclusive
                        # probe leaves a cached reading that is labelled as cached.
                        identity=old.get('_generation_identity'); unchanged=None
                        if isinstance(identity,dict) and old.get('_generation_hash') and old.get('_generation_model')==model and (old.get('_generation_fresh') is True or old.get('_generation_carried') is True):
                            try: unchanged=coordinator_generation_unchanged(transport,identity)
                            except (OSError,ValueError,KeyError,subprocess.SubprocessError): unchanged=None
                        elif identity is not None: unchanged=False
                        if unchanged is False: observe_coordinator_runtime(d,transport,model,stamp)
                        else:
                            d['_rpc']=old['_rpc']; d['_rpc_at']=old.get('_rpc_at'); d['_generation_hash']=old.get('_generation_hash')
                            if identity is not None: d['_generation_identity']=identity; d['_generation_model']=old.get('_generation_model')
                            if unchanged is True: d['_generation_fresh']=True; d['_rpc_at']=stamp
                            elif identity is not None: d['_generation_carried']=True
                try:
                    with phone_open(f'http://{host}:{ports["api"]}/metrics',timeout=2) as r: counters=parse_prometheus(r.read(65536).decode('utf-8','replace'))
                    count=counters.get('tokens_predicted_total'); active=counters.get('requests_processing')
                    if active is not None and active>=0: d['_processing']={'value':active,'observed_at':stamp}
                    prev=old.get('_counter') if old else None
                    d['_counter']={'count':count,'active':active,'time':time.monotonic()}
                    if active is not None and active>0 and count is not None and prev and isinstance(prev.get('active'),(int,float)) and prev['active']>0 and prev.get('count') is not None and count>=prev['count'] and time.monotonic()>prev['time']:
                        m['live_tokens_per_second']=metric((count-prev['count'])/(time.monotonic()-prev['time']),'llm:/metrics active token counter delta',stamp)
                    else: m['live_tokens_per_second']=metric()
                except (OSError,ValueError,urllib.error.URLError): pass
                worker_mb=status.get('workerMb')
                if detailed and private['verified'] and status.get('worker') is True and type(worker_mb) in (int,float) and worker_mb>0:
                    try:
                        rss=process_rss(transport,'rpcserver')
                        if status.get('coordinator') is True: rss+=process_rss(transport,'llamaserver',model)
                        d['_rss']={'value':rss,'observed_at':stamp}
                    except (OSError,ValueError,IndexError,subprocess.SubprocessError): pass
                elif old and old.get('_rss') and old.get('_verified_at') and time.time()-old['_verified_at']<70:
                    d['_rss']=old['_rss']
            except (OSError,ValueError,urllib.error.URLError):
                d['connectivity']['llm']='offline'
                if status.get('coordinator') is True: private['eligible']=False; private['eligibility_known']=False
            if status.get('worker') is True and status.get('coordinator') is False:
                if detailed and private['verified']:
                    try: d['_rss']={'value':process_rss(transport,'rpcserver'),'observed_at':stamp}
                    except (OSError,ValueError,IndexError,subprocess.SubprocessError): pass
                elif old and old.get('_rss') and old.get('_verified_at') and time.time()-old['_verified_at']<70: d['_rss']=old['_rss']
    except TimeoutError:
        carry_suspended_observations(d,old)
        d['connectivity']['adb']='suspended'
        if old and isinstance(identity,dict) and isinstance(identity.get('serial'),str) and passive_preservation_lease(identity['serial']):
            status=passive_preservation_status(host,old)
            if status is not None:
                apply_passive_preservation_metrics(m,status,stamp)
                d['connectivity']['distai']='online'; d['last_seen_at']=stamp; d['_observed_at']=stamp
            d['reservation']={'state':'busy','owner':'phone-preservation','reason':None}
        else: d['reservation']={'state':'unknown','owner':None,'reason':None}
    except (OSError,ValueError,subprocess.SubprocessError,json.JSONDecodeError,AdbError):
        # AdbError: adb no longer knows the transport (phone gone or its debugging port changed).
        # Uncaught, it ended the whole pass and froze every phone's readings (seen 04.12.2026).
        d['connectivity']['adb']='unknown'
    if m['thermal_status']['value'] is not None and not m['thermal_status']['stale'] and m['thermal_status']['value']>=3: d['state']='thermal_hold'; private['eligible']=False
    elif 'online' in d['connectivity'].values(): d['state']='online'
    elif d['connectivity']['distai']=='offline' and d['connectivity']['llm']=='offline': d['state']='offline'
    return d,private

CACHE['cluster']=cluster_snapshot([],{}, {})
PRIVATE={}; LAST_RATE={}; PROFILE_CACHE={}; RATE_SAVE_STATUS='unknown'
APP_KEEPER=app_keeper.AppKeeper()
BLE={'view':None}
FRONT_KEEPER=front_keeper.FrontKeeper(); FRONT_OLD_PATH=REG.root/'dashboard-front-keeper.json'
def load_front_old(path=None):
    # Settings as found on each phone before the keeper first changed them; needed to put them back.
    try:
        raw=(path or FRONT_OLD_PATH).read_bytes()
        data=json.loads(raw) if len(raw)<=65536 else None
    except (OSError,ValueError): return
    if isinstance(data,dict): FRONT_KEEPER.old.update({k:{a:b for a,b in v.items() if a in ('stay','mode','level') and isinstance(b,str) and b.isdigit()} for k,v in data.items() if isinstance(k,str) and len(k)<=64 and isinstance(v,dict)})
def save_front_old(path=None):
    target=path or FRONT_OLD_PATH; tmp=target.with_name(target.name+'.tmp')
    try: tmp.write_text(json.dumps(FRONT_KEEPER.old,separators=(',',':'))); os.replace(tmp,target); return True
    except OSError: return False
FRONT_SKIP_PATH=REG.root/'dashboard-front-skip.json'; NEVER_WAKE_PATH=REG.root/'never-wake.json'
def front_skip(path=None):
    # Phones the rule leaves alone: a JSON list of device ids, read on every use so that it can be changed
    # without a restart. For phones measured to gain nothing from a lit screen (POCO, Blackview: 04.12.2026).
    # state/never-wake.json is a second list with the same effect that scripts honour too: phones whose
    # screen must never be switched on (Pixel 9 Pro: defective panel, full white backlight).
    out=set()
    for source in ((path or FRONT_SKIP_PATH),)+(() if path else (NEVER_WAKE_PATH,)):
        try:
            raw=source.read_bytes()
            data=json.loads(raw) if len(raw)<=8192 else None
        except (OSError,ValueError): continue
        if isinstance(data,list): out|={x for x in data if isinstance(x,str) and len(x)<=64}
    return out
def front_pass():
    # One round of the rule 'Volle Leistung': phones whose screen is dark or whose cluster app is not in
    # front are brought back; with the rule off, what was changed on a phone is put back.
    with MUTEX:
        enabled=UI_SETTINGS.get('screenOn',False)
        rows=[(d['id'],(PRIVATE.get(d['id']) or {}).get('transport'),copy.deepcopy(d.get('_front')),(d.get('connectivity') or {}).get('distai')=='online',(d.get('reservation') or {}).get('state'),(d.get('connectivity') or {}).get('adb')=='online') for d in CACHE['devices'] if d.get('state')!='pending']
    before=json.dumps(FRONT_KEEPER.old,sort_keys=True); skip=front_skip()
    for name,transport,front,running,reservation,reachable in rows:
        if enabled and name not in skip: FRONT_KEEPER.observe(name,transport,front,running,reservation,now())
        elif reachable and name in FRONT_KEEPER.old: FRONT_KEEPER.release(name,transport)
    if json.dumps(FRONT_KEEPER.old,sort_keys=True)!=before: save_front_old()
def front_before_start(task=None):
    # A model takes the cores its phone is allowed at the moment it is loaded. So before a start every
    # phone that could carry it is brought to the front, and the collector reads the phones again.
    with MUTEX:
        if not UI_SETTINGS.get('screenOn',False): return 0
        rows=[(d['id'],(PRIVATE.get(d['id']) or {}).get('transport'),(d.get('reservation') or {}).get('state')) for d in CACHE['devices'] if d.get('state')=='online' and (d.get('connectivity') or {}).get('distai')=='online'
            and not ((d.get('_front') or {}).get('awake') is True and (d.get('_front') or {}).get('app_in_front') is True)]
    skip=front_skip(); rows=[r for r in rows if r[0] not in skip]
    if not rows: return 0
    if task is not None: ui_task_update(task,step='Handys nach vorn holen (Bildschirm an)',progress=5)
    before=json.dumps(FRONT_KEEPER.old,sort_keys=True)
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        done=list(pool.map(lambda row: FRONT_KEEPER.observe(row[0],row[1],{'awake':False,'app_in_front':False},True,row[2],now(),force=True),rows))
    if json.dumps(FRONT_KEEPER.old,sort_keys=True)!=before: save_front_old()
    moved=sum(1 for r in done if r and r.get('last_result')=='sent')
    if moved: FORCE_DETAIL.set(); time.sleep(FRONT_SETTLE_SECONDS)
    return moved
FRONT_SETTLE_SECONDS=8
def front_loop():
    while True:
        try: front_pass()
        except Exception: pass
        time.sleep(15)
def read_agent_file(transport,name):
    # A state file of the agent app (com.herd.phoneagent); None when the app or the file is missing.
    r=subprocess.run(['adb','-s',transport,'exec-out','run-as','com.herd.phoneagent','cat','files/herd/'+name],capture_output=True,timeout=4,check=False)
    if r.returncode or not r.stdout or len(r.stdout)>65536: return None
    try: value=json.loads(r.stdout)
    except ValueError: return None
    return value if isinstance(value,dict) else None
def ble_pass(read=read_agent_file):
    # One reading of the Bluetooth heartbeat: every reachable phone's own state, and what the listeners heard.
    with MUTEX:
        names=[d['id'] for d in CACHE['devices'] if d.get('state')!='pending']
        reachable={d['id']:(PRIVATE.get(d['id']) or {}).get('transport') for d in CACHE['devices'] if (d.get('connectivity') or {}).get('adb')=='online'}
    states={}; sightings={}
    for name,transport in reachable.items():
        if not isinstance(transport,str): continue
        try: states[name]=read(transport,'ble-state.json')
        except (OSError,subprocess.SubprocessError): states[name]=None
        if isinstance(states[name],dict) and states[name].get('listening') is True:
            try: sightings[name]=read(transport,'ble-sightings.json')
            except (OSError,subprocess.SubprocessError): sightings[name]=None
    view=phone_signals.ble_view(states,sightings,names); view['observed_at']=now()
    with MUTEX: BLE['view']=view
    return view
def ble_loop():
    while True:
        try: ble_pass()
        except Exception: pass
        time.sleep(20)
RATE_PATH=REG.root/'dashboard-last-rates.json'
def load_last_rates(path=RATE_PATH):
    try:
        with Path(path).open('rb') as f: raw=f.read(131073)
        if len(raw)>131072: return {}
        data=json.loads(raw)
        if not isinstance(data,dict) or data.get('version')!=1 or not isinstance(data.get('devices'),dict): return {}
        result={}
        for name,v in list(data['devices'].items())[:64]:
            if not isinstance(name,str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,63}',name) or not isinstance(v,dict): continue
            rate=v.get('rate'); model=v.get('model'); stamp=v.get('at')
            if type(rate) not in (int,float) or not math.isfinite(rate) or not 0<rate<=1000000 or not isinstance(model,str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,127}\.gguf',model): continue
            if not all(isinstance(v.get(k),str) and re.fullmatch(r'[0-9a-f]{64}',v[k]) for k in ('identity_hash','topology_hash','generation_hash')): continue
            try:
                t=datetime.datetime.fromisoformat(stamp.replace('Z','+00:00'))
                if t.tzinfo is None or t>datetime.datetime.now(datetime.timezone.utc)+datetime.timedelta(minutes=1): continue
            except (ValueError,TypeError,AttributeError): continue
            result[name]={'rate':rate,'model':model,'at':stamp,'identity_hash':v['identity_hash'],'topology_hash':v['topology_hash'],'generation_hash':v['generation_hash']}
        return result
    except (OSError,ValueError,TypeError): return {}
def save_last_rates(rates,path=RATE_PATH):
    path=Path(path); path.parent.mkdir(parents=True,exist_ok=True)
    keep=dict(sorted(rates.items(),key=lambda x:x[1]['at'],reverse=True)[:64])
    fd,tmp=tempfile.mkstemp(prefix='.dashboard-rates-',dir=path.parent)
    try:
        with os.fdopen(fd,'w',encoding='utf8') as f:
            if hasattr(os,'fchmod'): os.fchmod(f.fileno(),0o600)
            json.dump({'version':1,'devices':keep},f,separators=(',',':'),allow_nan=False); f.flush(); os.fsync(f.fileno())
        os.replace(tmp,path)
        if hasattr(os,'O_DIRECTORY'):
            directory=os.open(str(path.parent),os.O_RDONLY|os.O_DIRECTORY)
            try: os.fsync(directory)
            finally: os.close(directory)
    finally:
        if os.path.exists(tmp): os.unlink(tmp)
def attach_last_rate(device,private,item,serial):
    if not item or not isinstance(serial,str) or hashlib.sha256(serial.encode()).hexdigest()!=item.get('identity_hash'): return
    active_model=private.get('model'); rpc=device.get('_rpc')
    topology=bool(active_model and Path(active_model).name==item['model'] and rpc is not None and topology_digest(rpc)==item['topology_hash'])
    current=bool(topology and device.get('_generation_fresh') is True and device.get('_generation_hash')==item.get('generation_hash'))
    device['metrics']['last_request_tokens_per_second']=metric(item['rate'],'llm:completed request timings',item['at'],stale=not current)
    device['last_request']={'model':item['model'],'observed_at':item['at'],'current_topology':topology,'current_runtime':current}

def init_cluster_control():
    global CORE,CONTROL
    core_path=ROOT/'cluster/controller.py'; adapter_path=Path(__file__).with_name('cluster_adapter.py')
    if not core_path.is_file() or not adapter_path.is_file(): return
    spec=importlib.util.spec_from_file_location('phone_cluster_core',core_path); core=importlib.util.module_from_spec(spec); spec.loader.exec_module(core)
    spec=importlib.util.spec_from_file_location('dashboard_cluster_adapter',adapter_path); adapter=importlib.util.module_from_spec(spec); spec.loader.exec_module(adapter)
    CORE=core
    try: CONTROL=adapter.FleetAdapter(sys.modules[__name__],core)
    except (OSError,ValueError,TypeError): CONTROL=None

def public_plan(plan):
    if not isinstance(plan,dict): return None
    model=plan.get('model',{})
    result={'model':{k:model.get(k) for k in ('id','size_bytes','sha256','architecture','layers')},'coordinator_device_id':plan.get('coordinator_device_id'),'context_tokens':plan.get('context_tokens'),'assignments':copy.deepcopy(plan.get('assignments',[])),'estimate':plan.get('estimate')}
    if 'coordinator_tuning' in plan: result['coordinator_tuning']=copy.deepcopy(plan['coordinator_tuning'])
    return result

def bounded_catalog(directory, timeout=60):
    # A separate process makes the full, uncached disk hash interruptible.
    code=('import importlib.util,json,sys,resource; '
          'resource.setrlimit(resource.RLIMIT_FSIZE,(1048576,1048576)); '
          's=importlib.util.spec_from_file_location("catalog_core",sys.argv[1]); '
          'm=importlib.util.module_from_spec(s); s.loader.exec_module(m); '
          'print(json.dumps(m.catalog(sys.argv[2])))')
    with tempfile.TemporaryFile() as output:
        subprocess.run([sys.executable,'-B','-c',code,str(ROOT/'cluster/controller.py'),str(directory)],stdout=output,stderr=subprocess.DEVNULL,timeout=timeout,check=True)
        output.seek(0); raw=output.read(1024*1024+1)
    if len(raw)>1024*1024: raise ValueError('catalog_oversized')
    models=json.loads(raw)
    if not isinstance(models,list): raise ValueError('catalog_invalid')
    return models

def cluster_catalog():
    if CORE is None: raise ValueError('controller_unavailable')
    directory=ROOT/'models'
    if not directory.is_dir(): return []
    return [{k:m.get(k) for k in ('id','size_bytes','sha256','architecture','layers')} for m in bounded_catalog(directory)]

def whole_model_profile(path):
    # A model whose file the layer planner cannot read (Inkling-2-Mini: no attention head count in the
    # header; SenseNova-Loop: tensors not named by layer). It cannot be split over phones, but it can run
    # as a whole on a phone whose server is started from the shell with a build that knows it.
    size=path.stat().st_size
    with path.open('rb') as f:
        if CORE._read(f,4)!=b'GGUF': raise ValueError('invalid_gguf')
        if CORE._unpack(f,'I') not in (2,3): raise ValueError('unsupported_gguf_version')
        count,kvcount=CORE._unpack(f,'Q'),CORE._unpack(f,'Q')
        if count>1000000 or kvcount>1000000: raise ValueError('oversized_gguf_header')
        meta={}
        for _ in range(kvcount):
            key=CORE._string(f); kind=CORE._unpack(f,'I'); value=CORE._value(f,kind)
            if value is not None: meta[key]=value
    arch=meta.get('general.architecture'); layers=meta.get(f'{arch}.block_count')
    if not isinstance(arch,str) or type(layers) is not int or not 1<=layers<=4096: raise ValueError('missing_model_dimensions')
    digest=hashlib.sha256()
    with path.open('rb') as f:
        for chunk in iter(lambda: f.read(1024*1024),b''): digest.update(chunk)
    per=size//layers
    return {'id':path.name,'size_bytes':size,'sha256':digest.hexdigest(),'architecture':arch,'layers':layers,'layer_bytes':[per]*layers,'other_bytes':size-per*layers,
        'kv_bytes_per_token_layer':4096,'whole_only':True}
def profile_loop():
    fingerprints={}; cached={}
    while True:
        try:
            found={}
            for path in (ROOT/'models').iterdir():
                if not CORE.NAME.fullmatch(path.name) or path.is_symlink() or not path.is_file(): continue
                before=path.stat(); marker=(before.st_size,before.st_mtime_ns)
                if fingerprints.get(path.name)==marker: found[path.name]=cached[path.name]; continue
                try:
                    try: model=CORE.inspect_gguf(path)
                    except ValueError: model=whole_model_profile(path)
                    after=path.stat()
                    if (after.st_size,after.st_mtime_ns)!=marker: continue
                    fingerprints[path.name]=marker; found[path.name]=model
                except (OSError,ValueError,UnicodeError,OverflowError): continue
            cached=found; fingerprints={k:v for k,v in fingerprints.items() if k in found}
            with MUTEX: PROFILE_CACHE.clear(); PROFILE_CACHE.update(found)
        except OSError:
            with MUTEX: PROFILE_CACHE.clear()
        time.sleep(300)

def make_cluster_plan(req):
    if CORE is None or CONTROL is None: raise ValueError('controller_unavailable')
    required={'model_id','coordinator_device_id','device_ids','context_tokens'}
    if not isinstance(req,dict) or not required<=set(req) or set(req)-required-{'layer_counts','coordinator_tuning'}: raise ValueError('invalid_request')
    ids=req['device_ids']; modelid=req['model_id']; head=req['coordinator_device_id']; ctx=req['context_tokens']
    if not isinstance(ids,list) or not 1<=len(ids)<=64 or any(not isinstance(x,str) for x in ids) or len(set(ids))!=len(ids) or not isinstance(modelid,str) or not isinstance(head,str): raise ValueError('invalid_request')
    models=[x for x in bounded_catalog(ROOT/'models') if x['id']==modelid]
    if len(models)!=1: raise ValueError('model_unknown')
    with MUTEX: private=copy.deepcopy(PRIVATE); devices={d['id']:copy.deepcopy(d) for d in CACHE['devices']}
    if head not in ids: raise ValueError('coordinator_missing')
    if private.get(head,{}).get('legacy_worker_only'): raise ValueError('legacy_worker_cannot_coordinate')
    if devices.get(head,{}).get('_status_info',{}).get('can_coord') is False: raise ValueError('coordinator_capability_unavailable')
    if any(private.get(name,{}).get('legacy_worker_only') for name in ids) and ctx>4096: raise ValueError('legacy_worker_context_limit')
    nodes=[]; bindings={}
    for name in ids:
        p=private.get(name); d=devices.get(name)
        if not p or not d or not p.get('verified') or not p.get('eligible') or d.get('state')!='online': raise ValueError('device_unavailable')
        obs=d['metrics']['memory_available_bytes']; host=p['transport'].rsplit(':',1)[0]
        if obs['value'] is None or obs['stale'] or host not in p.get('addresses',[]) or not p.get('ports'): raise ValueError('device_unavailable')
        nodes.append({'id':name,'eligible':True,'available_bytes':obs['value'],'rpc':host+':'+str(p['ports']['rpc'])})
        ident=p.get('identity',{})
        if not isinstance(ident.get('serial'),str) or not isinstance(ident.get('model'),str): raise ValueError('device_unavailable')
        bindings[name]={'serial':ident['serial'],'model':ident['model'],'transport':p['transport'],'ports':copy.deepcopy(p['ports'])}
    plan=CORE.plan(models[0],head,nodes,ctx,layer_counts=req.get('layer_counts'))
    plan['_bindings']=bindings
    if 'coordinator_tuning' in req:
        plan['coordinator_tuning']=CONTROL.validate_coordinator_tuning(plan,req['coordinator_tuning'])
    return plan
def collector_status(devices,previous):
    observed=[d['_observed_at'] for d in devices if d.get('_observed_at')]
    return {'state':'ok' if observed else 'degraded','last_success_at':max(observed) if observed else previous}
def reconcile_history(devices):
    current={d['id'] for d in devices}
    for device_id in list(HISTORY_BINDINGS):
        if device_id not in current:
            for key in [key for key in HISTORY if key[0]==device_id]: del HISTORY[key]
            del HISTORY_BINDINGS[device_id]
    for d in devices:
        binding=d.get('_identity_hash')
        if HISTORY_BINDINGS.get(d['id'])!=binding:
            for key in [key for key in HISTORY if key[0]==d['id']]: del HISTORY[key]
            HISTORY_BINDINGS[d['id']]=binding

def record_history_points(devices,stamp,clock=None):
    clock=time.time() if clock is None else clock
    for d in devices:
        for k in UNITS:
            v=d['metrics'][k]
            value=v['value'] if v['value'] is not None and not v['stale'] else None
            observed=v['observed_at'] if value is not None else stamp
            q=HISTORY[(d['id'],k)]
            if (not q or clock-q[-1][0]>=60) and (not q or q[-1][1]!=observed or q[-1][2]!=value): q.append((clock,observed,value))

def collect_loop():
    global CACHE,PRIVATE
    cycle=0
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        while True:
            started=time.monotonic(); cycle+=1
            try:
                registry=REG.read(); ids=REG.identities()
                with MUTEX: old={d['id']:d for d in CACHE['devices']}
                items=[(k,v,ids.get(k,{})) for k,v in registry.items()]
                detailed=cycle%6==1 or FORCE_DETAIL.is_set(); FORCE_DETAIL.clear(); began=time.monotonic()
                def one(item):
                    # Whatever goes wrong with one phone stays with that phone.
                    try: return collect_one(item,old.get(item[0]),detailed)
                    except Exception:
                        gone={'id':item[0],'display_name':item[0],'hardware_model':None,'state':'unknown','last_seen_at':(old.get(item[0]) or {}).get('last_seen_at'),'connectivity':{'adb':'unknown','distai':'unknown','llm':'unknown'},
                            'metrics':{k:metric() for k in METRICS},'_observed_at':None,'reservation':{'state':'unknown','owner':None,'reason':None}}
                        return gone,{'verified':False,'eligible':False,'eligibility_known':False,'transport':item[1],'identity':item[2],'model':None,'addresses':[],'ports':None}
                results=list(pool.map(one,items))
                # The page's rule 'Selbstheilung' switches this off together with the reconnect timer.
                healing=heal_enabled()
                for item,(d,p) in zip(items,results):
                    # A phone that answers adb while its app stays silent gets the worker started again.
                    record=APP_KEEPER.observe(d['id'],item[1],d.get('connectivity'),(d.get('reservation') or {}).get('state'),now(),enabled=healing)
                    if record: d['_app_keeper']=record
                devices=[d for d,p in results]; private={d['id']:p for d,p in results}
                preservation=read_preservation(); ingestion=ingest_summaries(); destinations=destination_summaries(); public_scopes,public_scopes_truncated=read_public_scopes()
                cleanup=read_bounded_json(Path.home()/'.local/state/phone-cluster-optimization/status.json')
                benchmark=benchmark_phase(read_bounded_json(REG.root/'benchmark-phase.json',65536))
                for d in devices:
                    ident=ids.get(d['id'])
                    summary=join_ingest(preservation_record(preservation,d['id'],ident),ingestion.get(d['id']),ident)
                    d['preservation']=join_destinations(summary,destinations.get(d['id']),ident)
                    if d['preservation'] is None: d['preservation']=empty_preservation()
                    d['preservation']['source_scopes']=source_scopes(d['preservation'],public_scopes,d['id'],ident)
                    d['preservation']['source_scopes_truncated']=public_scopes_truncated
                    d['cleanup']=cleanup_summary(cleanup,d['id'],ident)
                    d['cleanup_progress']=cleanup_progress(d['id'],ident)
                with MUTEX:
                    for d in devices:
                        item=LAST_RATE.get(d['id'])
                        ident=ids.get(d['id'],{})
                        serial=ident.get('serial') if isinstance(ident,dict) else None
                        attach_last_rate(d,private[d['id']],item,serial)
                stamp=now(); eligible=[d for d in devices if private[d['id']]['eligible'] and d['state']=='online']
                totals=[d['metrics']['memory_total_bytes'] for d in eligible]
                available=[d['metrics']['memory_available_bytes'] for d in eligible]
                excluded=excluded_devices(devices,private,eligible)
                rss=[d.get('_rss') for d in eligible]
                used=sum(x['value'] for x in rss) if eligible and all(x and x.get('value') is not None for x in rss) else None
                total,free,usable,ceiling=pool_memory(totals,available,HEADROOM)
                timestamps=[x['observed_at'] for x in totals if x['value'] is not None and not x['stale']] + [x['observed_at'] for x in available if x['value'] is not None and not x['stale']] + ([x['observed_at'] for x in rss] if used is not None else [])
                agg={'total_bytes':total,'available_bytes':free,'usable_bytes':usable,'capacity_ceiling_bytes':ceiling,'used_bytes':used,'used_kind':'rss' if used is not None else 'unknown','observed_at':min(timestamps) if timestamps else None,'stale':False,'source':'adb:/proc/meminfo; configured reserve; process RSS' if used is not None else 'adb:/proc/meminfo; configured reserve','eligible_device_ids':[d['id'] for d in eligible],'headroom_bytes_per_device':HEADROOM,'partial':any(x['reason'] in ('eligibility_unknown','suspended') for x in excluded),'excluded':excluded}
                with MUTEX:
                    reconcile_history(devices)
                    record_history_points(devices,stamp)
                    collector=collector_status(devices,CACHE['collector']['last_success_at'])
                    collector['rate_persistence']=RATE_SAVE_STATUS
                    cluster=cluster_snapshot(devices,private,agg); track_thermal(devices); track_battery(devices)
                    budget,basis=planner_policy_budget(devices,eligible,cluster); agg['planner_policy_budget_bytes']=budget; agg['planner_policy_basis']=basis
                    attach_runtime(devices,cluster)
                    CACHE={'schema_version':1,'generated_at':stamp,'collector':collector,'devices':devices,'model_memory':agg,'internal_storage':internal_storage_snapshot(devices),'cluster':cluster,'benchmark_phase':benchmark}; PRIVATE=private
                    if detailed: DETAIL['at']=began
            except Exception:
                with MUTEX: CACHE['collector']['state']='degraded'
            time.sleep(max(.1,10-(time.monotonic()-started)))

# ---- Page contract (design v3): extras the collector does not hold, and operator actions ----
LLM_REQUESTS=collections.deque(maxlen=20); UI_NOTICES=collections.deque(maxlen=6); UI_STATE={'timers':[],'herdr':{'connected':False,'latencyMs':0,'feed':[]},'thermal_fired':0,'thermal_last':'','thermal_hot':set(),'latency':{},'pair':0}
UI_TASKS=collections.deque(maxlen=12); UI_TASK_SEQ=[0]; MODEL_PRESETS_PATH=REG.root/'dashboard-model-presets.json'; HERDR_PEERS=('codex','claude-desktop','jarvis','pricebot','hermes')
MODEL_ERRORS={'insufficient_per_node_memory':'zu wenig freier Arbeitsspeicher','device_unavailable':'Gerät nicht bereit','model_unknown':'Modell nicht im Katalog','controller_unavailable':'Modellsteuerung nicht verfügbar','no_coordinator':'kein Handy kann gerade koordinieren','coordinator_capability_unavailable':'Gerät kann nicht koordinieren'}
HERDR_CLIENT=os.environ.get('DASHBOARD_HERDR_CLIENT',str(Path.home()/'.local/bin/herdr-coop')); HERDR_ACTOR=os.environ.get('DASHBOARD_HERDR_ACTOR','jarvis'); HERDR_THREAD='phone-cluster'
TIMER_UNITS={'phone-preservation.timer':('Rohsicherung ins Archiv','alle Handys → Archiv auf dem Steuerrechner'),'phone-media-ingest.timer':('Medien ins Fotoarchiv','Archiv → Fotoarchiv'),'phone-optimization.timer':('Bereinigung geprüfter Kopien','alle Handys'),'phone-fleet-reconnect.timer':('Wiederverbinden und Worker prüfen','alle Handys · etwa alle 30 s')}
# Fixed read-only commands of the cluster console. The page sends the label; only the
# argv stored here ever reaches a device, so no request text is passed to a shell.
SHELL_COMMANDS={'uptime':('uptime',),'free -m':('free','-m'),'df -h /data':('df','-h','/data'),'hostname':('getprop','ro.product.model'),'date':('date',),'uname -a':('uname','-a'),
    'cat /proc/loadavg':('cat','/proc/loadavg'),'getprop ro.build.version.release':('getprop','ro.build.version.release'),'ip addr':('ip','-4','addr','show','wlan0'),'top':('top','-b','-n','1','-m','8')}

def record_llm_request(name,model,tokens,elapsed_ms,rate,status):
    with MUTEX:
        cluster=CACHE.get('cluster') or {}
        route=[a['device_id'] for a in cluster.get('assignments',[]) if a.get('device_id')] if cluster.get('coordinator_device_id')==name else [name]
        LLM_REQUESTS.appendleft({'time':ui_contract.clock(time.time()),'model':ui_contract.model_label(Path(model).name)[0],'route':route or [name],'tokens':tokens,'ms':round(elapsed_ms),'tokPerSec':round(rate,2) if rate is not None else None,'status':status,'_mono':time.monotonic()})

def ui_task(title,target,ref):
    with MUTEX:
        UI_TASK_SEQ[0]+=1
        task={'id':'t-'+str(UI_TASK_SEQ[0]),'time':datetime.datetime.now().strftime('%H:%M'),'title':title,'target':target,'status':'running','progress':5,'step':'','ref':ref}
        UI_TASKS.appendleft(task)
    return task

def ui_task_update(task,**fields):
    with MUTEX: task.update(fields)

def load_model_presets(path=None):
    try:
        raw=(path or MODEL_PRESETS_PATH).read_bytes()
        data=json.loads(raw) if len(raw)<=65536 else None
    except (OSError,ValueError): return {}
    return {k:v for k,v in data.items() if isinstance(k,str) and isinstance(v,dict)} if isinstance(data,dict) else {}

def remember_model_preset(plan,path=None):
    # The way a model was last started successfully is how a single click starts it again.
    if not isinstance(plan,dict) or not isinstance((plan.get('model') or {}).get('id'),str): return
    ids=[a.get('device_id') for a in plan.get('assignments',[]) if isinstance(a,dict)]
    if not ids or any(not isinstance(x,str) for x in ids) or plan.get('coordinator_device_id') not in ids or type(plan.get('context_tokens')) is not int: return
    preset={'coordinator_device_id':plan['coordinator_device_id'],'device_ids':ids,'context_tokens':plan['context_tokens']}
    if isinstance(plan.get('coordinator_tuning'),dict): preset['coordinator_tuning']=plan['coordinator_tuning']
    target=path or MODEL_PRESETS_PATH; presets=load_model_presets(target); presets[plan['model']['id']]=preset
    tmp=target.with_name(target.name+'.tmp')
    try:
        tmp.write_text(json.dumps(presets,separators=(',',':'))); os.replace(tmp,target)
    except OSError: pass

AUTO_CONTEXT_TOKENS=2048

def ready_nodes():
    # Phones that may carry model layers right now, with the speed each one measured for itself.
    with MUTEX:
        private=copy.deepcopy(PRIVATE); devices=copy.deepcopy(CACHE['devices'])
    nodes=[]
    for d in devices:
        item=private.get(d['id'],{}); memory=d['metrics']['memory_available_bytes']; transport=item.get('transport')
        if d.get('state')!='online' or not item.get('verified') or not item.get('eligible') or not item.get('ports') or not isinstance(transport,str): continue
        if (d.get('reservation') or {}).get('state') not in (None,'none') or type(memory['value']) is not int or memory['stale']: continue
        host=transport.rsplit(':',1)[0]
        if host not in item.get('addresses',[]): continue
        info=d.get('_status_info') or {}; bench=info.get('bench') or {}
        nodes.append({'id':d['id'],'eligible':True,'available_bytes':memory['value'],'rpc':host+':'+str(item['ports']['rpc']),'speed':bench.get('gbps') or 0.0,
            'can_coord':info.get('can_coord') is not False and not item.get('legacy_worker_only'),'variant':info.get('variant'),'models':list(info.get('models') or []),
            'busy':info.get('coordinator') is True or info.get('replica') is True})
    return nodes

def expected_rate(speed,size):
    # Memory throughput divided by model size. Checked against one measurement only
    # (Mistral 7B on the Pixel: 4.47 predicted, 4.5 measured). Small models are not
    # memory-bound, so no figure is given for them instead of a wrong one.
    if not speed or not size or size<2_000_000_000: return None
    return round(speed*1e9/size,1)

def auto_model_request(model_id,ctx=AUTO_CONTEXT_TOKENS,nodes=None):
    # 1. If one phone can hold the whole model, use the fastest such phone: no network hop.
    # 2. Otherwise the fastest coordinator plus as few of the fastest workers as needed.
    #    The layer split stays with the controller's planner: a split that put 30 of 32
    #    layers on the coordinator was measured slower than the planner's own split
    #    (research/wifi-powersave-latency-20261204.md), so no layer counts are forced here.
    with MUTEX: profile=copy.deepcopy(PROFILE_CACHE.get(model_id))
    if not isinstance(profile,dict) or not isinstance(profile.get('layer_bytes'),list): raise ValueError('model_unknown')
    nodes=ready_nodes() if nodes is None else nodes
    heads=sorted((n for n in nodes if n['can_coord']),key=lambda n:(-n['speed'],n['id']))
    whole=profile.get('whole_only') is True
    if whole:
        # Only a phone whose server is started from the shell can be given a build that knows this model.
        outside=shell_runner_devices(); heads=[n for n in heads if n['id'] in outside]
    if not heads: raise ValueError('no_coordinator')
    for node in heads:
        try: CORE.plan(profile,node['id'],[node],ctx)
        except ValueError: continue
        size=profile.get('size_bytes') or sum(profile['layer_bytes'])+profile.get('other_bytes',0)
        return {'model_id':model_id,'coordinator_device_id':node['id'],'device_ids':[node['id']],'context_tokens':ctx},{'mode':'solo','devices':[node['id']],
            'expected_tokens_per_second':expected_rate(node['speed'],size),'basis':'fastest phone that holds the whole model'}
    for node in heads:
        # No phone holds the file by the planner's rule, but one whose server is started from the shell holds
        # the model by its measured memory use.
        if node.get('busy') or model_id not in node.get('models',()) or outside_fit(model_id,node) is None: continue
        return {'model_id':model_id,'coordinator_device_id':node['id'],'device_ids':[node['id']],'context_tokens':ctx},{'mode':'solo','devices':[node['id']],
            'expected_tokens_per_second':None,'basis':'measured memory use of this model on a phone whose server is started from the shell'}
    if whole: raise ValueError('insufficient_per_node_memory')   # never split: the phone app's build cannot load it
    # The coordinator loads the file and hands the layers out, so it must be a phone that holds the file:
    # with the fastest phone as coordinator and the file on another one the start failed (04.12.2026).
    head=next((n for n in heads if model_id in n.get('models',())),heads[0]); workers=sorted((n for n in nodes if n['id']!=head['id']),key=lambda n:(-n['speed'],n['id']))
    for count in range(1,len(workers)+1):
        chosen=[head]+workers[:count]; ordered=[head]+sorted(workers[:count],key=lambda n:n['id'])
        try: CORE.plan(profile,head['id'],chosen,ctx)
        except ValueError: continue
        request={'model_id':model_id,'coordinator_device_id':head['id'],'device_ids':[n['id'] for n in ordered],'context_tokens':ctx}
        counts=speed_layer_counts(profile,ordered,ctx)
        if counts: request['layer_counts']=counts
        return request,{'mode':'shared','devices':[n['id'] for n in ordered],'expected_tokens_per_second':None,
            'basis':'fastest coordinator and the fewest fast workers that hold the model'+('; layers by measured speed' if counts else '')}
    raise ValueError('insufficient_per_node_memory')

def speed_layer_counts(profile,ordered,ctx):
    # More layers on the faster phones, by the speeds the balancer measured for whole copies. Only when a
    # measurement of the same model exists for every phone of the split; otherwise the planner's own split.
    names=[n['id'] for n in ordered]
    with MUTEX: tables=[copy.deepcopy(t) for t in POOL_RATES.values() if isinstance(t,dict)]
    rates=next(([float(t[x]) for x in names] for t in tables if all(type(t.get(x)) in (int,float) and t[x]>0 for x in names)),None)
    if rates is None: return None
    try:
        layers=profile['layers']; per=max(profile['layer_bytes'])+ctx*profile.get('kv_bytes_per_token_layer',0)
        caps=[int(max(0,CORE.node_budget_bytes(n['available_bytes'],i==0)-(profile.get('other_bytes',0) if i==0 else 0))//per) for i,n in enumerate(ordered)]
        counts=replica_pool.weighted_layer_counts(layers,rates,caps)
        if not counts: return None
        result=dict(zip(names,counts))
        CORE.plan(profile,ordered[0]['id'],ordered,ctx,layer_counts=result)   # the planner has the last word on memory
        return result
    except (ValueError,KeyError,TypeError,AttributeError,ZeroDivisionError): return None
def model_request(model_id,presets):
    # The calculator decides where the model runs. A measured CPU tuning from the last
    # successful start is kept only if the calculator picks that same single phone.
    request,_=auto_model_request(model_id)
    preset=presets.get(model_id) or {}
    stored=preset['coordinator_tuning'] if isinstance(preset.get('coordinator_tuning'),dict) and preset.get('device_ids')==request['device_ids'] and preset.get('context_tokens')==request['context_tokens'] else None
    # Without a kept setting for this placement: the thread settings derived from the phone's own cores
    # (batch threads on the fast cores where there are four; see replica_pool.thread_tuning). A kept one
    # that asks for more generation threads than the phone has fast cores now is not used either.
    with MUTEX: derived=next((copy.deepcopy((d.get('_status_info') or {}).get('tuning')) for d in CACHE['devices'] if d['id']==request['coordinator_device_id']),None)
    tuning=replica_pool.usable_tuning(stored,derived)
    if isinstance(tuning,dict): request['coordinator_tuning']=tuning
    return request

def auto_fit_overview():
    # What the calculator would do for every catalogue model right now; for the page.
    with MUTEX: names=sorted(PROFILE_CACHE)
    nodes=ready_nodes(); out={}
    for name in names:
        try: out[name]=auto_model_request(name,nodes=nodes)[1]
        except ValueError as exc: out[name]={'mode':None,'reason':str(exc)}
        except Exception: out[name]={'mode':None,'reason':'unknown'}
    return out

MODEL_READY_ATTEMPTS=7; MODEL_READY_WAIT_SECONDS=5
FORCE_DETAIL=threading.Event(); DETAIL={'at':0.0}; FRESH_SAMPLE_TIMEOUT_SECONDS=45

def wait_for_fresh_sample(timeout=None):
    # Memory is read on detailed collector passes only. Ask for one now and wait for it,
    # so that placement is decided on readings taken after the click, not before a stop.
    since=time.monotonic(); deadline=since+(FRESH_SAMPLE_TIMEOUT_SECONDS if timeout is None else timeout)
    FORCE_DETAIL.set()
    while time.monotonic()<deadline:
        if DETAIL['at']>since: return True
        time.sleep(0.5)
    return False

def model_job(kind,model_id,task):
    # Runs with CLUSTER_OP_LOCK held by the caller; always releases it.
    deadline_assigned=False
    try:
        if kind=='load':
            front_before_start(task)
            ui_task_update(task,step='Freien Arbeitsspeicher neu messen',progress=10)
            wait_for_fresh_sample()
            ui_task_update(task,step='Plan prüfen',progress=15)
            # Right after a stop the collector needs a tick or two before it lists the
            # phones as ready again; wait for that instead of failing the click.
            for attempt in range(MODEL_READY_ATTEMPTS):
                try: plan=make_cluster_plan(model_request(model_id,load_model_presets())); break
                except ValueError as exc:
                    if str(exc) not in ('device_unavailable','no_coordinator') or attempt==MODEL_READY_ATTEMPTS-1: raise
                    FORCE_DETAIL.set()
                    ui_task_update(task,step='Warte, bis das Handy wieder bereit gemeldet ist'); time.sleep(MODEL_READY_WAIT_SECONDS)
            ui_task_update(task,step='Modell auf das Handy bringen und starten',progress=35,target=' · '.join(a['device_id'] for a in plan['assignments']))
            CONTROL.operation_deadline=time.monotonic()+1200; deadline_assigned=True
            CONTROL._phase_budget(3)
            result=CORE.Controller(CONTROL).start(plan)
            remember_model_preset(result.get('plan') if isinstance(result,dict) else plan)
        else:
            ui_task_update(task,step='Modell stoppen',progress=40)
            CORE.Controller(CONTROL).stop()
        ui_task_update(task,status='ok',progress=100,step='')
    except Exception as exc:
        code=str(exc)
        ui_task_update(task,status='error',step='',target=MODEL_ERRORS.get(code,'nicht bestätigt – Zustand in der klassischen Ansicht prüfen' if kind=='load' else 'Stopp nicht bestätigt'))
    finally:
        if deadline_assigned: CONTROL.operation_deadline=None
        CLUSTER_OP_LOCK.release()

def start_model_job(kind,model_id):
    if CORE is None or CONTROL is None: return 'Die Modellsteuerung ist nicht verfügbar.'
    if not isinstance(model_id,str) or not CORE.NAME.fullmatch(model_id): return 'Unbekanntes Modell.'
    with MUTEX: known=model_id in PROFILE_CACHE
    if pooled_model()==model_id: return start_pool_job('stop',model_id) if kind=='unload' else 'Dieses Modell läuft bereits als Kopien auf mehreren Handys.'
    state=CONTROL.data.get('state'); active=((CONTROL.data.get('plan') or {}).get('model') or {}).get('id') if state=='active' else None
    if kind=='load':
        if not known: return 'Dieses Modell liegt nicht im Katalog auf dem Steuerrechner.'
        if state not in (None,'idle','stopped','unconfigured','failed'): return 'Es ist bereits ein Modell geladen oder im Wechsel. Erst entladen.'
        # The calculator picked one phone whose server is started from the shell: one copy in the pool.
        # If that is not possible right now, the load goes through the app as before.
        outside=shell_runner_devices()
        if outside and POOL is not None and pooled_model() is None:
            with MUTEX:
                whole=(PROFILE_CACHE.get(model_id) or {}).get('whole_only') is True
                holders=sorted(d['id'] for d in CACHE['devices'] if d['id'] in outside and model_id in ((d.get('_status_info') or {}).get('models') or []))
            if whole:
                # Only a server started from the shell can load this model. The readings behind this click may be
                # a minute old (a model was just unloaded), so the job decides after a fresh measurement.
                if not holders: return 'Dieses Modell braucht einen eigenen Modell-Server und liegt auf keinem dafür eingerichteten Handy.'
                return start_pool_job('start',model_id,limit=1,only=holders[0],precheck=False)
            try: chosen=auto_model_request(model_id)[0]['device_ids']
            except (ValueError,KeyError,TypeError): chosen=[]
            if len(chosen)==1 and chosen[0] in outside and start_pool_job('start',model_id,limit=1,only=chosen[0]) is None: return None
    elif active!=model_id: return 'Dieses Modell wird nicht vom Dashboard verwaltet oder ist nicht geladen.'
    if not CLUSTER_OP_LOCK.acquire(blocking=False): return 'Gerade läuft eine andere Modellaktion oder eine Anfrage.'
    task=ui_task(ui_contract.model_label(model_id)[0]+(' laden' if kind=='load' else ' entladen'),'',model_id)
    threading.Thread(target=model_job,args=(kind,model_id,task),daemon=True).start()
    return None

# ---- Whole-model copies behind the balancer ("Geteilt" on the page) ----------------------
# One copy of the model per phone, each on its own hardware, so the phones' speeds add up
# for requests that arrive together. Splitting one model's layers over phones is the
# controller's job above and is only used when a model does not fit on one phone.
POOL_RATES_PATH=REG.root/'dashboard-replica-rates.json'; POOL_RATES={}; POOL_RATES_STATE={'saved':0.0,'dirty':False}
# Requests one copy takes at a time. Measured on the Pixel 9 Pro on 04.12.2026: with the
# phone app's copy settings two requests on one copy fell from 4.4 to about 0.5 tok/s in
# total. So one request per copy; more only once the app's thread settings are corrected.
POOL_SLOTS_PER_COPY=max(1,int(os.environ.get('DASHBOARD_POOL_SLOTS','1'))); POOL_MAX_COPIES=8; POOL_MIN_COPIES=2; POOL_QUEUE_SECONDS=90; POOL_DRAIN_SECONDS=30
POOL_ERRORS={'no_copy_fits':'eine ganze Kopie passt gerade auf kein bereites Handy','too_few_copies':'eine ganze Kopie passt gerade nur auf ein Handy – Kopien lohnen erst ab zwei','model_missing':'Modell liegt nicht auf dem Handy',
    'insufficient_per_node_memory':'zu wenig freier Arbeitsspeicher','cannot_hold_whole_model':'kann kein ganzes Modell tragen','device_busy':'Gerät ist reserviert','thermal_hold':'Gerät ist zu warm','thermal_unknown':'Wärmestatus unbekannt',
    'model_hash_mismatch':'Modelldatei auf dem Handy weicht ab','model_unreadable':'Modelldatei nicht prüfbar','replica_start_failed':'Start auf dem Handy fehlgeschlagen','start_unconfirmed':'Start nicht bestätigt','stop_unconfirmed':'Stopp nicht bestätigt – Handy bleibt reserviert',
    'pool_busy':'es laufen bereits Kopien','busy':'gerade läuft eine andere Modellaktion','no_copy_started':'keine Kopie ist gestartet','runs_other_model':'trägt gerade ein anderes Modell','needs_other_server':'die Handy-App kann dieses Modell nicht laden','model_unknown':'Modell nicht im Katalog'}

SHELL_RUNNER_PATH=REG.root/'dashboard-shell-runner.json'
def shell_runner_devices(path=None):
    # Phones whose model server is started from the adb shell instead of by the app (replica_pool, shell
    # runner): a JSON list of device ids, read on every use. The Pixel 9 Pro is on it: its panel must stay
    # dark, and from the shell its model runs on all four fast cores (5.6 against 3.5 tok/s, 04.12.2026).
    return set(shell_runner_config(path))
def shell_runner_config(path=None):
    # {device id: {model id or 'default': server binary on the phone}}. The file is either a list of ids
    # (the app's own binary) or an object that names another binary per phone and, if needed, per model.
    try:
        raw=(path or SHELL_RUNNER_PATH).read_bytes()
        data=json.loads(raw) if len(raw)<=8192 else None
    except (OSError,ValueError): return {}
    if isinstance(data,list): return {x:{} for x in data if isinstance(x,str) and len(x)<=64}
    if not isinstance(data,dict): return {}
    return {k:{a:b for a,b in v.items() if isinstance(a,str) and isinstance(b,str) and len(a)<=160 and len(b)<=160} if isinstance(v,dict) else {} for k,v in data.items() if isinstance(k,str) and len(k)<=64}
def shell_runner_binary(name,model_id):
    entry=shell_runner_config().get(name) or {}
    return entry.get(model_id) or entry.get('default')
RESIDENT_PATH=REG.root/'dashboard-model-resident.json'
def measured_resident(path=None):
    # {model id: bytes of memory the model was measured to take when started from the shell}. For models
    # whose file is far larger than what they keep in memory (Inkling-2-Mini: 11.6 GB file, 5.5 GB in use).
    try:
        raw=(path or RESIDENT_PATH).read_bytes()
        data=json.loads(raw) if len(raw)<=8192 else None
    except (OSError,ValueError): return {}
    return {k:v for k,v in data.items() if isinstance(k,str) and type(v) is int and 0<v<=2**40} if isinstance(data,dict) else {}
def outside_fit(model_id,node):
    # Bytes to reserve if this phone can hold the model by its measured memory use, started from the shell; else None.
    need=measured_resident().get(model_id)
    if need is None or node['id'] not in shell_runner_devices(): return None
    try: return need if CORE.node_budget_bytes(node['available_bytes'],True)>=need else None
    except (ValueError,TypeError,AttributeError): return None
def init_replica_pool():
    global POOL
    if CORE is None: return
    verify=(lambda host,ports,model: CONTROL._verify_model_http(host,ports,model)) if CONTROL is not None else None
    try: POOL=replica_pool.ReplicaPool(sys.modules[__name__],CORE,verify_http=verify,shell_devices=shell_runner_devices,shell_binary=shell_runner_binary)
    except (OSError,ValueError,TypeError): POOL=None; return
    POOL_RATES.update(load_pool_rates())
    if POOL.data.get('state')!='stopped' or POOL.data.get('members'):
        # After a restart of this service the copies keep running on the phones: adopt them.
        try: POOL.recover()
        except Exception: pass
    sync_balancer()

def pooled_model():
    # Model id while copies exist in any state, else None.
    if POOL is None or (POOL.data.get('state')=='stopped' and not POOL.data.get('members')): return None
    return (POOL.data.get('model') or {}).get('id')

def load_pool_rates(path=None):
    try:
        raw=(path or POOL_RATES_PATH).read_bytes()
        data=json.loads(raw) if len(raw)<=262144 else None
    except (OSError,ValueError): return {}
    if not isinstance(data,dict): return {}
    return {model:{name:float(rate) for name,rate in rates.items() if isinstance(name,str) and type(rate) in (int,float) and math.isfinite(rate) and 0<rate<=100000} for model,rates in data.items() if isinstance(model,str) and isinstance(rates,dict)}

def save_pool_rates(path=None):
    target=path or POOL_RATES_PATH; tmp=target.with_name(target.name+'.tmp')
    try:
        tmp.write_text(json.dumps(POOL_RATES,separators=(',',':'))); os.replace(tmp,target); return True
    except OSError: return False

def pool_rate(model_id,name,speed,size):
    # Speed of one copy on this phone: what the balancer measured there, else an estimate from
    # the phone's own memory benchmark. The estimate only ranks phones until a request ran.
    known=(POOL_RATES.get(model_id) or {}).get(name)
    if type(known) in (int,float) and known>0: return float(known),True
    return (speed*1e9/size if speed and size else None),False

def replica_candidates(model_id,ctx=AUTO_CONTEXT_TOKENS,nodes=None):
    # The calculator for copies: every ready phone that holds the whole model, fastest first.
    with MUTEX: profile=copy.deepcopy(PROFILE_CACHE.get(model_id))
    if not isinstance(profile,dict) or not isinstance(profile.get('layer_bytes'),list): raise ValueError('model_unknown')
    nodes=ready_nodes() if nodes is None else nodes
    size=profile.get('size_bytes') or sum(profile['layer_bytes'])+profile.get('other_bytes',0)
    fits=[]; left={}
    for node in nodes:
        if not node['can_coord']: left[node['id']]='cannot_hold_whole_model'; continue
        if node.get('busy'): left[node['id']]='runs_other_model'; continue
        if model_id not in node.get('models',()): left[node['id']]='model_missing'; continue
        if profile.get('whole_only') is True and node['id'] not in shell_runner_devices(): left[node['id']]='needs_other_server'; continue
        try: need=CORE.plan(profile,node['id'],[node],ctx)['assignments'][0]['estimated_bytes']
        except ValueError:
            need=outside_fit(model_id,node)
            if need is None: left[node['id']]='insufficient_per_node_memory'; continue
        rate,measured=pool_rate(model_id,node['id'],node['speed'],size)
        fits.append({'id':node['id'],'need_bytes':need,'rate':rate,'measured':measured})
    fits.sort(key=lambda x:(-(x['rate'] or 0),x['id']))
    return fits,left

def copies_overview():
    # Where copies of each catalogue model could run right now; for the page.
    with MUTEX: names=sorted(PROFILE_CACHE)
    nodes=ready_nodes(); out={}
    for name in names:
        try: fits,left=replica_candidates(name,nodes=nodes)
        except Exception: continue
        out[name]={'devices':[x['id'] for x in fits[:POOL_MAX_COPIES]],'rates':{x['id']:round(x['rate'],2) for x in fits[:POOL_MAX_COPIES] if x['rate'] and x['measured']},'left':left}
    return out

def sync_balancer():
    # The balancer serves exactly the copies the pool reports as ready.
    if POOL is None: BALANCER.configure([]); return
    model=(POOL.data.get('model') or {}).get('id'); ready=POOL.ready()
    with MUTEX:
        speed={d['id']:((d.get('_status_info') or {}).get('bench') or {}).get('gbps') for d in CACHE['devices']}; size=(PROFILE_CACHE.get(model) or {}).get('size_bytes')
    items=[]
    for member in ready:
        rate,measured=pool_rate(model,member['id'],speed.get(member['id']),size)
        items.append({'id':member['id'],'slots':min(member['slots'],POOL_SLOTS_PER_COPY),'rate':rate,'measured':measured})
    BALANCER.configure(items)

class ClientGone(Exception):
    # The browser or script that asked is no longer there; nothing is retried for it.
    pass

POOL_SOCKETS={}; POOL_SOCKETS_LOCK=threading.Lock(); POOL_FAILS={}; POOL_HEAL={}; POOL_HEAL_SECONDS=20; POOL_HEAL_ATTEMPTS=3; POOL_CUT_AFTER_FAILS=3

def cut_copy(name):
    # A request still waiting on a copy that went away would wait out its whole time limit: the
    # phone keeps the connection open while its server shuts down (seen 04.12.2026, 300 s).
    # Closing the connection here lets the request move to another copy if nothing reached its client yet.
    with POOL_SOCKETS_LOCK: socks=list(POOL_SOCKETS.get(name,()))
    for sock in socks: shutdown_socket(sock)
    return len(socks)

def heal_enabled():
    # Bringing a lost copy back follows the page's "Selbstheilung" switch.
    with MUTEX: return any(t.get('id')=='phone-fleet-reconnect.timer' and t.get('on') for t in UI_STATE['timers'])

def pool_drain(timeout=None):
    # No new requests to any copy; give the running ones a moment to finish, then cut what is left.
    names=[item['id'] for item in BALANCER.snapshot()['copies']]
    for name in names: BALANCER.mark(name,healthy=False)
    deadline=time.monotonic()+(POOL_DRAIN_SECONDS if timeout is None else timeout); idle=False
    while time.monotonic()<deadline:
        if not any(item['inflight'] for item in BALANCER.snapshot()['copies']): idle=True; break
        time.sleep(0.5)
    if not idle:
        for name in names: cut_copy(name)
    return idle

def pool_heal_job(names):
    # Runs with POOL_OP_LOCK held by the caller; always releases it.
    try:
        model=pooled_model(); started=[]; why={}
        if model and POOL.data.get('state')=='active':
            fits,left=replica_candidates(model)
            chosen=[{'id':x['id'],'need_bytes':x['need_bytes']} for x in fits if x['id'] in names]
            why={name:left.get(name,'device_unavailable') for name in names if name not in [c['id'] for c in chosen]}
            if chosen:
                result=POOL.add(chosen); sync_balancer(); started=result['started']; why.update(result['failed'])
        for name in names:
            entry=POOL_HEAL.get(name)
            if entry is None: continue
            if name in started: POOL_HEAL.pop(name,None); continue
            entry['tries']+=1; entry['due']=time.monotonic()+POOL_HEAL_SECONDS*2**entry['tries']
            if entry['tries']>=POOL_HEAL_ATTEMPTS:
                POOL_HEAL.pop(name,None); ui_notice('Modellkopie auf '+name+' kommt nicht zurück ('+POOL_ERRORS.get(why.get(name),'nicht bestätigt')+').','warn')
        if started: ui_notice('Modellkopie läuft wieder auf '+', '.join(started)+'.')
    except Exception: pass
    finally: POOL_OP_LOCK.release()

def fail_test(name):
    # A real failure, not a show: the copy on this phone is cut off and stopped. The balancer has
    # to carry on with the other copies and self-healing has to bring this one back.
    if POOL is None or pooled_model() is None or name not in POOL.data.get('members',{}): return 'Der Ausfalltest braucht ein Handy, das gerade eine Modellkopie trägt („Geteilt“).'
    if not POOL_OP_LOCK.acquire(blocking=False): return 'Gerade läuft eine andere Modellaktion.'
    task=ui_task('Ausfalltest',name,name)
    threading.Thread(target=fail_test_job,args=(name,task),daemon=True).start()
    return None

def fail_test_job(name,task):
    # Runs with POOL_OP_LOCK held by the caller; always releases it.
    try:
        ui_task_update(task,step='Kopie abschneiden und beenden',progress=30)
        BALANCER.mark(name,healthy=False); cut=cut_copy(name)
        result=POOL.stop(only=[name]); sync_balancer()
        if result['failed']: ui_task_update(task,status='error',step='',target=name+' · '+POOL_ERRORS['stop_unconfirmed']); return
        heal=heal_enabled() and POOL.data.get('state')=='active'
        if heal: POOL_HEAL[name]={'due':time.monotonic()+POOL_HEAL_SECONDS,'tries':0}
        ui_task_update(task,status='ok',progress=100,step='',target=name+' · Kopie beendet, '+str(cut)+(' laufende Anfrage' if cut==1 else ' laufende Anfragen')+' umgeleitet · '+('Neustart in etwa '+str(POOL_HEAL_SECONDS)+' s' if heal else 'kein Neustart'))
    except Exception: ui_task_update(task,status='error',step='',target=name+' · nicht bestätigt')
    finally: POOL_OP_LOCK.release()

def pool_job(kind,model_id,task,limit=None,only=None):
    # Runs with POOL_OP_LOCK held by the caller; always releases it.
    # kind: 'start' copies, 'stop' them, or 'solo' = stop them and run the model on one phone again.
    alone=False; problem=None
    try:
        try:
            if kind=='start':
                solo=CONTROL is not None and CONTROL.data.get('state')=='active' and ((CONTROL.data.get('plan') or {}).get('model') or {}).get('id')==model_id
                if solo:
                    # The phone that runs the model alone is usually the fastest copy, so it joins.
                    if not CLUSTER_OP_LOCK.acquire(blocking=False): raise ValueError('busy')
                    try:
                        ui_task_update(task,step='Einzelbetrieb beenden',progress=10); CORE.Controller(CONTROL).stop(); alone=True
                    finally: CLUSTER_OP_LOCK.release()
                front_before_start(task)
                ui_task_update(task,step='Freien Arbeitsspeicher neu messen',progress=20)
                wait_for_fresh_sample()
                wanted=min(limit or POOL_MAX_COPIES,POOL_MAX_COPIES); fits=[]
                for attempt in range(MODEL_READY_ATTEMPTS):
                    fits,left=replica_candidates(model_id)
                    if only is not None: fits=[x for x in fits if x['id']==only]
                    # After the stop above the collector needs a tick before that phone is listed again.
                    # A named phone gets the same patience as the phone that just gave up the model: its free
                    # memory may still be the reading from before the unload.
                    if not (alone or only is not None) or len(fits)>=min(wanted,POOL_MIN_COPIES) or attempt==MODEL_READY_ATTEMPTS-1: break
                    FORCE_DETAIL.set(); ui_task_update(task,step='Warte, bis das Handy wieder bereit gemeldet ist'); time.sleep(MODEL_READY_WAIT_SECONDS)
                chosen=fits[:wanted]
                if not chosen: raise ValueError('no_copy_fits')
                if len(chosen)<POOL_MIN_COPIES and limit is None: raise ValueError('too_few_copies')
                with MUTEX: profile=copy.deepcopy(PROFILE_CACHE.get(model_id))
                ui_task_update(task,step='Kopien prüfen und starten',progress=40,target=' · '.join(x['id'] for x in chosen))
                result=POOL.start(profile,AUTO_CONTEXT_TOKENS,[{'id':x['id'],'need_bytes':x['need_bytes']} for x in chosen])
                sync_balancer()
                if not result['started']: raise ValueError(next(iter(result['failed'].values()),'no_copy_started'))
                note=' · '.join(result['started'])
                if result['failed']: note+=' · nicht gestartet: '+', '.join(name+' ('+POOL_ERRORS.get(why,why)+')' for name,why in sorted(result['failed'].items()))
                alone=False; ui_task_update(task,status='ok',progress=100,step='',target=note)
            else:
                ui_task_update(task,step='Laufende Anfragen auslaufen lassen',progress=30)
                pool_drain()
                ui_task_update(task,step='Kopien stoppen',progress=60)
                result=POOL.stop(); sync_balancer()
                if result['failed']: raise ValueError('stop_unconfirmed')
                if kind=='solo': alone=True
                else: ui_task_update(task,status='ok',progress=100,step='')
        except Exception as exc: problem=str(exc)
        with MUTEX: app_can=(PROFILE_CACHE.get(model_id) or {}).get('whole_only') is not True
        if problem and only is not None and kind=='start' and app_can: alone=True   # the single copy from the shell did not start: load through the app
        if alone:
            # Back to one phone: asked for, or because the copies did not start. The operator
            # is never left without the model they had.
            if CLUSTER_OP_LOCK.acquire(blocking=False):
                model_job('load',model_id,task)
                if problem: ui_notice('Kopien nicht gestartet ('+POOL_ERRORS.get(problem,'nicht bestätigt')+'); das Modell läuft wieder auf einem Handy.','warn')
            else: ui_task_update(task,status='error',step='',target='Kopien gestoppt – das Modell bitte neu laden')
        elif problem: ui_task_update(task,status='error',step='',target=POOL_ERRORS.get(problem,'nicht bestätigt'))
    finally:
        POOL_OP_LOCK.release()

def start_pool_job(kind,model_id,limit=None,only=None,precheck=True):
    if CORE is None or POOL is None: return 'Die Modellsteuerung ist nicht verfügbar.'
    if not isinstance(model_id,str) or not CORE.NAME.fullmatch(model_id): return 'Unbekanntes Modell.'
    if limit is not None and (type(limit) is not int or not 1<=limit<=POOL_MAX_COPIES): return 'Ungültige Zahl an Kopien.'
    current=pooled_model()
    if kind=='start':
        with MUTEX: known=model_id in PROFILE_CACHE
        if not known: return 'Dieses Modell liegt nicht im Katalog auf dem Steuerrechner.'
        if current is not None: return 'Es laufen bereits Kopien eines Modells. Erst entladen.'
        # Decide before anything is stopped whether copies are worth it at all.
        solo=CONTROL is not None and CONTROL.data.get('state')=='active' and ((CONTROL.data.get('plan') or {}).get('model') or {}).get('id')==model_id
        if precheck:
            try: fits,left=replica_candidates(model_id)
            except ValueError as exc: return 'Kopien nicht möglich: '+POOL_ERRORS.get(str(exc),'Modell unbekannt')+'.'
            if only is not None: fits=[x for x in fits if x['id']==only]
            count=len(fits)+(1 if solo else 0)
            if count==0: return 'Kopien nicht möglich: '+POOL_ERRORS['no_copy_fits']+'.'
            if count<POOL_MIN_COPIES and limit is None: return 'Kopien nicht möglich: '+POOL_ERRORS['too_few_copies']+'.'
    elif current!=model_id: return 'Von diesem Modell laufen keine Kopien.'
    if not POOL_OP_LOCK.acquire(blocking=False): return 'Gerade läuft eine andere Modellaktion.'
    title={'start':' als Kopien starten','stop':' entladen','solo':' auf ein Handy zurücknehmen'}[kind]
    task=ui_task(ui_contract.model_label(model_id)[0]+title,'',model_id)
    threading.Thread(target=pool_job,args=(kind,model_id,task,limit,only),daemon=True).start()
    return None

def set_model_mode(model_id,mode):
    # "Geteilt" = one whole copy on each phone that holds the model; "Einzeln" = one phone.
    if mode not in ('shared','solo'): return 'Unbekannte Betriebsart.'
    if POOL is None: return 'Die Modellsteuerung ist nicht verfügbar.'
    pooled=pooled_model()==model_id
    if mode=='shared': return None if pooled else start_pool_job('start',model_id)
    return start_pool_job('solo',model_id) if pooled else None

def set_strategy(name):
    try: BALANCER.set_strategy(name)
    except (ValueError,TypeError): return 'Unbekannte Verteilstrategie.'
    with MUTEX: UI_SETTINGS['strategy']=name
    return None if save_ui_settings() else 'Die Einstellung gilt, konnte aber nicht gespeichert werden.'

POOL_SOLO_RESTARTS=[]
def pool_watch_step():
    # Health of every copy for the balancer, phone state for "Akku schonen", measured speeds for
    # the calculator, and the restart of copies that were lost.
    if POOL is None or POOL_OP_LOCK.locked(): return
    clock=time.monotonic()
    if POOL.data.get('state') in ('active','uncertain'):
        only_copy=sorted(POOL.data.get('members',{})) if len(POOL.data.get('members',{}))==1 else []; model_before=(POOL.data.get('model') or {}).get('id')
        seen=POOL.watch(); lost=sorted(name for name,ok in seen.items() if ok is None)
        for name,ok in seen.items():
            if ok is True: POOL_FAILS.pop(name,None); BALANCER.mark(name,healthy=True); continue
            POOL_FAILS[name]=POOL_FAILS.get(name,0)+1
            if ok is False: BALANCER.mark(name,healthy=False)
            # One missed answer only keeps new requests away; running ones are cut when the copy is
            # gone or has not answered several times in a row.
            if ok is None or POOL_FAILS[name]>=POOL_CUT_AFTER_FAILS: cut_copy(name)
        if lost:
            sync_balancer()
            for name in lost: POOL_FAILS.pop(name,None); POOL_HEAL[name]={'due':clock+POOL_HEAL_SECONDS,'tries':0}
            ui_notice('Modellkopie auf '+', '.join(lost)+' wurde beendet; das Handy ist wieder frei.','warn')
            if lost==only_copy and model_before and pooled_model() is None and heal_enabled():
                # The model ran as one copy (a phone whose server is started from the shell) and that copy is
                # gone: start it again, at most three times in ten minutes.
                POOL_SOLO_RESTARTS[:]=[t for t in POOL_SOLO_RESTARTS if clock-t<600]
                if len(POOL_SOLO_RESTARTS)<3:
                    POOL_SOLO_RESTARTS.append(clock)
                    # Without the quick check: the phone's free memory is still the reading from when the copy ran.
                    if start_pool_job('start',model_before,limit=1,only=lost[0],precheck=False) is None: ui_notice('Das Modell wird auf '+lost[0]+' neu gestartet.','info')
        with MUTEX: devices={d['id']:d for d in CACHE['devices'] if d['id'] in seen}
        for name,d in devices.items():
            m=d['metrics']; info=d.get('_status_info') or {}; heat=m['thermal_status']
            BALANCER.mark(name,battery=m['battery_percent']['value'],temp=m['temperature_c']['value'],charging=info.get('charging'),
                # A capped clock counts too: the Pixel halved its speed while its thermal status was still 0 or 1.
                throttled=bool(heat['value'] is not None and not heat['stale'] and heat['value']>=2) or (d.get('_clock_cap') or {}).get('capped') is True)
        model=(POOL.data.get('model') or {}).get('id'); rates=BALANCER.rates()
        if model and rates:
            known=POOL_RATES.setdefault(model,{})
            for name,rate in rates.items():
                if abs(known.get(name,0)-rate)>0.02*rate: known[name]=round(rate,3); POOL_RATES_STATE['dirty']=True
            if POOL_RATES_STATE['dirty'] and time.monotonic()-POOL_RATES_STATE['saved']>60:
                if save_pool_rates(): POOL_RATES_STATE.update(saved=time.monotonic(),dirty=False)
    if pooled_model() is None or POOL.data.get('state')!='active': POOL_HEAL.clear(); return
    due=sorted(name for name,entry in POOL_HEAL.items() if entry['due']<=clock)
    if due and heal_enabled() and POOL_OP_LOCK.acquire(blocking=False):
        threading.Thread(target=pool_heal_job,args=(due,),daemon=True).start()

def pool_watch_loop():
    while True:
        try: pool_watch_step()
        except Exception: pass
        time.sleep(3)

def herdr_send(text):
    # Operator text from the page. "@name ..." asks one member; anything else informs the others.
    text=' '.join(str(text).split())
    if not text or len(text)>1000: return 'Nachricht leer oder zu lang.'
    kind='status'; recipients=[x for x in HERDR_PEERS if x!=HERDR_ACTOR]
    match=re.fullmatch(r'@([a-z-]+)\s+(.+)',text)
    if match:
        name={'claude':'claude-desktop','price':'pricebot'}.get(match.group(1),match.group(1))
        if name not in HERDR_PEERS or name==HERDR_ACTOR: return 'Unbekannter Empfänger. Möglich: '+', '.join('@'+x for x in HERDR_PEERS if x!=HERDR_ACTOR)
        recipients=[name]; kind='request'; text=match.group(2)
    payload={'actor':HERDR_ACTOR,'op':'message.send','args':{'to':recipients,'body':'[Betreiber · Phone-Dashboard] '+text,'thread':HERDR_THREAD,'kind':kind},'request_id':'phone-dashboard-send-'+uuid.uuid4().hex}
    try:
        result=subprocess.run([HERDR_CLIENT],input=json.dumps(payload)+'\n',text=True,capture_output=True,timeout=15,check=False)
        response=json.loads(result.stdout)
    except (OSError,ValueError,subprocess.SubprocessError): return 'herdr hat nicht geantwortet – ob die Nachricht ankam, ist offen.'
    if result.returncode or not isinstance(response,dict) or not response.get('ok'): return 'herdr hat die Nachricht abgelehnt.'
    with MUTEX:
        feed=[{'dir':'out','text':HERDR_ACTOR+' → '+', '.join(recipients)+': [Betreiber · Phone-Dashboard] '+text[:120],'time':ui_contract.clock(time.time())}]+UI_STATE['herdr'].get('feed',[])
        UI_STATE['herdr']=dict(UI_STATE['herdr'],feed=feed[:5])
    return None

KEEPALIVE={'procs':{},'seen':None,'fired':0,'last':''}
UI_SETTINGS_PATH=REG.root/'dashboard-ui-settings.json'; UI_SETTINGS={'battery':True,'radioAwake':True,'screenOn':True,'deepThink':False,'quickRoute':False,'solo':[],'strategy':'least'}
def chat_body(model,messages,limit,stream,temperature,think):
    # What the phone's model server is asked. Without `think` a model with a thinking phase answers at once:
    # Qwythos 9B on the Pixel solved 11 of 12 tasks in 3.4 minutes that way, 12 of 12 in 38 minutes with it
    # (04.12.2026). A model without such a phase ignores the switch.
    body={'model':model,'messages':messages,'max_tokens':limit,'stream':stream}
    if temperature is not None: body['temperature']=temperature
    if not think: body['chat_template_kwargs']={'enable_thinking':False}
    return body
BATTERY_HOLD_PERCENT=20; BATTERY={'held':set(),'fired':0,'last':''}
QUICK_ROUTE={'fired':0,'last':''}
def quick_route_target(name,messages,wish=None):
    # The switch "simple question -> fast model": rule quickRoute, or 'route':'auto' in the request; 'fixed'
    # keeps a request where it was sent. It acts only while one model runs as copies and a clearly smaller or
    # larger one is split over phones, and only on requests addressed to one of the two. Returns the phone to
    # ask and, when the switch decided, what it decided.
    if wish=='fixed' or (wish is None and not UI_SETTINGS.get('quickRoute',False)) or POOL is None or CONTROL is None: return name,None
    try:
        if POOL.data.get('state')!='active' or CONTROL.data.get('state')!='active': return name,None
        copies=[m['id'] for m in POOL.ready()]; members=POOL.data.get('members') or {}; plan=CONTROL.data.get('plan') or {}; head=plan.get('coordinator_device_id')
        if not copies or not isinstance(head,str) or (name!=head and name not in members): return name,None
        models={'copies':POOL.data.get('model') or {},'split':plan.get('model') or {}}
        pick=question_route.choose(messages,models['copies'].get('size_bytes'),models['split'].get('size_bytes'))
    except (AttributeError,KeyError,TypeError): return name,None
    if pick is None: return name,None
    target=head if pick['side']=='split' else (name if name in members else copies[0])
    if target!=name:
        with MUTEX: QUICK_ROUTE['fired']+=1; QUICK_ROUTE['last']=ui_contract.clock(time.time())
    return target,{'kind':pick['kind'],'reason':pick['reason'],'model':safe_label(models[pick['side']].get('id'))}

def load_ui_settings(path=None):
    try:
        raw=(path or UI_SETTINGS_PATH).read_bytes()
        data=json.loads(raw) if len(raw)<=65536 else None
    except (OSError,ValueError): return
    if not isinstance(data,dict): return
    for key in ('battery','radioAwake','screenOn','deepThink','quickRoute'):
        if type(data.get(key)) is bool: UI_SETTINGS[key]=data[key]
    if isinstance(data.get('solo'),list): UI_SETTINGS['solo']=sorted({x for x in data['solo'] if isinstance(x,str) and len(x)<=64})[:64]
    if data.get('strategy') in balancer.STRATEGIES: UI_SETTINGS['strategy']=data['strategy']; BALANCER.set_strategy(data['strategy'])

def save_ui_settings(path=None):
    target=path or UI_SETTINGS_PATH; tmp=target.with_name(target.name+'.tmp')
    try:
        tmp.write_text(json.dumps({'battery':UI_SETTINGS['battery'],'radioAwake':UI_SETTINGS['radioAwake'],'screenOn':UI_SETTINGS.get('screenOn',False),'deepThink':UI_SETTINGS.get('deepThink',False),'quickRoute':UI_SETTINGS.get('quickRoute',False),'solo':sorted(UI_SETTINGS['solo']),'strategy':UI_SETTINGS['strategy']},separators=(',',':'))); os.replace(tmp,target); return True
    except OSError: return False

def eligibility_holds(name,status):
    # Reasons the operator's rules keep an otherwise ready phone out of new model plans.
    holds=[]
    if not isinstance(status,dict): status={}
    level=status.get('battery')
    if UI_SETTINGS['battery'] and status.get('charging') is False and type(level) in (int,float) and 0<=level<BATTERY_HOLD_PERCENT: holds.append('battery')
    if name in UI_SETTINGS['solo']: holds.append('solo')
    return holds

def track_battery(devices):
    # Counts phones entering the battery hold; caller holds MUTEX.
    held={d['id'] for d in devices if 'battery' in (d.get('_holds') or [])}
    fresh=held-BATTERY['held']
    if fresh: BATTERY['fired']+=len(fresh); BATTERY['last']=ui_contract.clock(time.time())
    BATTERY['held']=held

def set_timer(unit,on):
    # Start or stop one of the known user timers for this boot of the host; enabling at boot is untouched.
    if unit not in TIMER_UNITS: return 'Unbekannter Zeitplan.'
    try: subprocess.run(['systemctl','--user','start' if on else 'stop',unit],capture_output=True,timeout=10,check=True)
    except (OSError,subprocess.SubprocessError): return 'Der Zeitplan ließ sich nicht umschalten.'
    try:
        timers=read_timers()
        with MUTEX: UI_STATE['timers']=timers
    except (OSError,ValueError,KeyError,TypeError,subprocess.SubprocessError): pass
    return None

def set_rule(rule,on):
    if type(on) is not bool: return 'Ungültiger Schaltzustand.'
    if rule=='thermal': return 'Der Hitzeschutz ist fest eingebaut und lässt sich nicht abschalten.'
    if rule=='failover': return set_timer('phone-fleet-reconnect.timer',on)
    if rule in ('battery','radioAwake','screenOn','deepThink','quickRoute'):
        with MUTEX: UI_SETTINGS[rule]=on
        return None if save_ui_settings() else 'Die Einstellung gilt, konnte aber nicht gespeichert werden.'
    return 'Diese Regel gibt es im Betrieb nicht.'

def set_device_mode(name,mode):
    with MUTEX: known=any(d['id']==name and d.get('state')!='pending' for d in CACHE['devices']); cluster=CACHE.get('cluster') or {}
    if not known or mode not in ('shared','solo'): return 'Unbekanntes Gerät oder unbekannte Betriebsart.'
    with MUTEX:
        solo=set(UI_SETTINGS['solo']); solo.add(name) if mode=='solo' else solo.discard(name); UI_SETTINGS['solo']=sorted(solo)
    if not save_ui_settings(): return 'Die Einstellung gilt, konnte aber nicht gespeichert werden.'
    if mode=='solo' and any(a.get('device_id')==name for a in cluster.get('assignments',[])): return name+' trägt gerade ein Modell. „Einzeln“ gilt ab dem nächsten Laden.'
    return None
KEEPALIVE_TAIL_SECONDS=20

def keepalive_targets():
    # LAN addresses of every phone in a distributed runtime, and whether tokens are being
    # produced right now. A single-device runtime has no link to keep awake.
    with MUTEX:
        cluster=CACHE.get('cluster') or {}; ids=[a['device_id'] for a in cluster.get('assignments',[]) if isinstance(a,dict) and a.get('device_id')]
        if len(ids)<2 or cluster.get('state') not in ('active','degraded'): return set(),False
        head=next((d for d in CACHE['devices'] if d['id']==cluster.get('coordinator_device_id')),None)
        processing=bool(head and ((head.get('_processing') or {}).get('value') or 0)>0)
        hosts=set()
        for name in ids:
            item=PRIVATE.get(name,{}); transport=item.get('transport')
            if not item.get('verified') or not isinstance(transport,str): continue
            host=transport.rsplit(':',1)[0]
            try:
                if private_ip(ipaddress.ip_address(host)): hosts.add(host)
            except ValueError: pass
    return hosts,processing

def keepalive_step(now=None):
    # Android only honours DistAI's low-latency Wi-Fi lock with the screen on, so with dark
    # displays the radios doze between packets (measured: up to 270 ms per echo). While a
    # distributed model is working, twenty small echoes per second per phone keep them awake.
    now=time.monotonic() if now is None else now
    hosts,processing=keepalive_targets()
    if not UI_SETTINGS['radioAwake']: hosts=set()
    if hosts and (processing or CLUSTER_OP_LOCK.locked()): KEEPALIVE['seen']=now
    wanted=hosts if hosts and KEEPALIVE['seen'] is not None and now-KEEPALIVE['seen']<KEEPALIVE_TAIL_SECONDS else set()
    for host in list(KEEPALIVE['procs']):
        proc=KEEPALIVE['procs'][host]
        if host not in wanted or proc.poll() is not None:
            if proc.poll() is None: proc.terminate()
            del KEEPALIVE['procs'][host]
    if wanted and not KEEPALIVE['procs']: KEEPALIVE['fired']+=1; KEEPALIVE['last']=ui_contract.clock(time.time())
    for host in sorted(wanted-set(KEEPALIVE['procs'])):
        # -w bounds every child, so nothing keeps echoing if this service dies.
        KEEPALIVE['procs'][host]=subprocess.Popen(['ping','-q','-i','0.05','-w','120',host],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    return wanted

def keepalive_loop():
    while True:
        try: keepalive_step()
        except Exception: pass
        time.sleep(0.5)

def measure_link():
    # One ICMP echo between two idle phones per round; the matrix fills over time and
    # never competes with a model action, a chat or a benchmark.
    if CLUSTER_OP_LOCK.locked(): return
    with MUTEX:
        if (CACHE.get('benchmark_phase') or {}).get('state')=='running': return
        ready=[(d['id'],PRIVATE.get(d['id'],{})) for d in CACHE['devices'] if d.get('state')=='online' and (d.get('reservation') or {}).get('state') in (None,'none')]
        ready=[(name,p['transport'],p['transport'].rsplit(':',1)[0]) for name,p in ready if p.get('verified') and isinstance(p.get('transport'),str) and p['transport'].rsplit(':',1)[0] in p.get('addresses',[])]
        pairs=[(a,b) for i,a in enumerate(ready) for b in ready[i+1:]]
        if not pairs: return
        UI_STATE['pair']=(UI_STATE['pair']+1)%len(pairs); (a,transport,_),(b,_,address)=pairs[UI_STATE['pair']]
    try: text=adb_run(transport,'ping','-c','1','-W','1',address,timeout=4)
    except (OSError,ValueError,subprocess.SubprocessError): text=''
    match=re.search(r'time=([0-9]+(?:\.[0-9]+)?) ms',text)
    with MUTEX:
        if match: UI_STATE['latency'][a+'|'+b]=(float(match.group(1)),time.monotonic())
        else: UI_STATE['latency'].pop(a+'|'+b,None)

def ui_notice(text,level='info'):
    with MUTEX: UI_NOTICES.appendleft({'level':level,'text':text,'time':ui_contract.clock(time.time()),'_mono':time.monotonic()})

def read_timers():
    raw=subprocess.run(['systemctl','--user','list-timers','--all','--no-pager','--output=json'],capture_output=True,timeout=5,check=True).stdout
    items=json.loads(raw); out=[]
    if not isinstance(items,list): raise ValueError('timers_invalid')
    # Whether a timer is switched on is its unit state. A timer whose job is running
    # right now has no next elapse yet and must not look paused.
    shown=subprocess.run(['systemctl','--user','show',*TIMER_UNITS,'-p','Id','-p','ActiveState'],capture_output=True,timeout=5,check=True).stdout.decode('utf-8','replace')
    active={}
    for block in shown.split('\n\n'):
        fields=dict(line.split('=',1) for line in block.splitlines() if '=' in line)
        if fields.get('Id'): active[fields['Id']]=fields.get('ActiveState')=='active'
    for unit,(title,target) in TIMER_UNITS.items():
        item=next((x for x in items if isinstance(x,dict) and x.get('unit')==unit),None)
        nxt=item.get('next') if item else None
        on=active.get(unit) is True; planned=type(nxt) is int and nxt>0
        left=nxt/1e6-time.time() if planned else None
        text=None if not on else ('läuft gerade' if left is None else ('läuft gerade oder gleich' if left<90 else 'in '+(str(int(left//3600))+' h ' if left>=3600 else '')+str(int(left%3600//60))+' min'))
        when=datetime.datetime.fromtimestamp(nxt/1e6).strftime('%H:%M') if on and planned else (datetime.datetime.now().strftime('%H:%M') if on else '–')
        out.append({'id':unit,'time':when,'title':title,'target':target,'on':on,'nextText':text})
    return out

def ui_history(devices):
    # Real minute samples for the page's small charts; caller holds MUTEX. Gaps stay gaps.
    out={}; clock=time.time(); series=[]
    for d in devices:
        load=[(t,v) for t,s,v in HISTORY.get((d['id'],'cpu_percent'),()) if v is not None and t>=clock-2400]
        heat=[v for t,s,v in HISTORY.get((d['id'],'temperature_c'),()) if v is not None and t>=clock-2400][-30:]
        if load or heat: out[d['id']]={'hist':[round(v,1) for t,v in load if t>=clock-900][-9:],'heat':[round(x,1) for x in heat]}
        series.append({int(t//60):v for t,v in load})
    minutes=sorted({m for item in series for m in item})[-40:]
    total=[round(sum(item[m] for item in series if m in item)/sum(1 for item in series if m in item),1) for m in minutes]
    return out,total

def read_herdr():
    started=time.monotonic()
    payload={'actor':HERDR_ACTOR,'op':'board.snapshot','args':{'limit':40},'request_id':'phone-dashboard-read-'+uuid.uuid4().hex}
    result=subprocess.run([HERDR_CLIENT],input=json.dumps(payload)+'\n',text=True,capture_output=True,timeout=10,check=False)
    response=json.loads(result.stdout)
    if result.returncode or not isinstance(response,dict) or not response.get('ok'): raise ValueError('herdr_unavailable')
    feed=[]
    for item in response['result'].get('messages',[]):
        if not isinstance(item,dict) or item.get('thread')!=HERDR_THREAD or not isinstance(item.get('body'),str) or item['body'].startswith('[herdr-runtime]'): continue
        text=' '.join(item['body'].split())
        feed.append({'dir':'out' if item.get('sender')==HERDR_ACTOR else 'in','text':str(item.get('sender'))+' → '+str(item.get('recipient'))+': '+(text[:157]+'…' if len(text)>158 else text),'time':ui_contract.clock(item.get('created_at'))})
    return {'connected':True,'latencyMs':round((time.monotonic()-started)*1000),'feed':feed[:5]}

def ui_extras_loop():
    # Timers are a local systemd read every 30 s. The Herdr board is a shared service:
    # one read every five minutes is enough for a status line and a short feed.
    tick=0
    while True:
        try: timers=read_timers()
        except (OSError,ValueError,KeyError,TypeError,subprocess.SubprocessError): timers=None
        herdr=None
        if tick%10==0:
            try: herdr=read_herdr()
            except (OSError,ValueError,KeyError,TypeError,subprocess.SubprocessError): herdr={'connected':False,'latencyMs':0,'feed':[]}
        with MUTEX:
            if timers is not None: UI_STATE['timers']=timers
            if herdr is not None: UI_STATE['herdr']=herdr
        try: measure_link()
        except Exception: pass
        if CORE is not None:
            try:
                fit=auto_fit_overview(); copies=copies_overview()
                with MUTEX: UI_STATE['fit']=fit; UI_STATE['copies']=copies
            except Exception: pass
        tick+=1; time.sleep(30)

def track_thermal(devices):
    # Counts transitions into the hold that the planner already enforces; caller holds MUTEX.
    hot={d['id'] for d in devices if d.get('state')=='thermal_hold'}
    fresh=hot-UI_STATE['thermal_hot']
    if fresh: UI_STATE['thermal_fired']+=len(fresh); UI_STATE['thermal_last']=ui_contract.clock(time.time())
    UI_STATE['thermal_hot']=hot

def bluetooth_row(ble,capable):
    # The heartbeat of the agent app once at least one phone sends or listens; before that, what the phones could do.
    if not isinstance(ble,dict) or not (ble.get('senders') or ble.get('listeners')): return {'name':'Bluetooth LE','role':'nicht eingerichtet','value':capable,'on':False}
    fresh=sum(1 for v in ble.get('heard',{}).values() if v.get('fresh'))
    return {'name':'Bluetooth LE','role':'Lebenszeichen ohne WLAN','value':str(fresh)+' von '+str(len(ble['senders']))+' gehört · '+str(len(ble['listeners']))+' hören mit','on':fresh>0}

def link_summary(devices,private,ble=None):
    # What actually carries cluster traffic right now, read from the verified transports.
    wlan=sum(1 for d in devices if d.get('state') in ('online','thermal_hold') and private.get(d['id'],{}).get('verified') and ':' in str(private[d['id']].get('transport') or ''))
    enrolled=[d for d in devices if d.get('state')!='pending']
    def capable(feature):
        known=[d for d in enrolled if isinstance(d.get('_features'),list)]
        return str(sum(1 for d in known if feature in d['_features']))+' von '+str(len(known))+' fähig' if known else 'unbekannt'
    return [{'name':'WLAN 5 GHz','role':'Daten und Tensoren','value':str(wlan)+(' Gerät' if wlan==1 else ' Geräte'),'on':wlan>0},
        {'name':'Wi-Fi Direct','role':'nicht eingerichtet','value':capable('wifi_direct'),'on':False},
        bluetooth_row(ble,capable('ble')),
        {'name':'NFC','role':'nicht eingerichtet','value':capable('nfc'),'on':False},
        {'name':'USB-C','role':'Einrichtung','value':'nicht verbunden','on':False}]

RADIO_FEATURES=(('nfc','feature:android.hardware.nfc\n'),('ble','feature:android.hardware.bluetooth_le\n'),('wifi_direct','feature:android.hardware.wifi.direct\n'),('wifi_aware','feature:android.hardware.wifi.aware\n'))
FEATURE_CACHE={}

def radio_features(transport,identity_hash):
    # Hardware capabilities do not change; ask each identified phone once per service run.
    if identity_hash not in FEATURE_CACHE:
        text=safe_adb_run(transport,'pm','list','features')
        if not text or 'feature:' not in text: return None
        text=text.replace('\r','')+'\n'
        FEATURE_CACHE[identity_hash]=sorted(name for name,marker in RADIO_FEATURES if marker in text)
    return list(FEATURE_CACHE[identity_hash])

DEVICE_LABELS_PATH=REG.root/'dashboard-device-labels.json'; DEVICE_LABELS={'mtime':None,'data':{}}

def device_labels(path=None):
    # Names for the page, written by the operator: {"Phone06": {"label": "Galaxy M13", "brand": "Samsung"}}.
    # The registry id stays the key everywhere else. Read again whenever the file changes.
    target=path or DEVICE_LABELS_PATH
    try: mtime=target.stat().st_mtime_ns
    except OSError: return {}
    if DEVICE_LABELS['mtime']!=mtime:
        try:
            raw=target.read_bytes(); data=json.loads(raw) if len(raw)<=65536 else {}
        except (OSError,ValueError): data={}
        clean={}; taken=set()
        for key in sorted(data) if isinstance(data,dict) else ():
            item=data[key]; label=item.get('label') if isinstance(item,dict) else None; brand=item.get('brand') if isinstance(item,dict) else None
            if not isinstance(key,str) or not isinstance(label,str) or not re.fullmatch(r'[\w .+\-]{1,24}',label.strip()) or label.strip() in taken: continue
            taken.add(label.strip())
            clean[key]={'label':label.strip(),'brand':brand.strip() if isinstance(brand,str) and re.fullmatch(r'[\w .+\-]{1,24}',brand.strip()) else None}
        DEVICE_LABELS.update(mtime=mtime,data=clean)
    return copy.deepcopy(DEVICE_LABELS['data'])

def ui_snapshot():
    now=time.monotonic()
    with MUTEX:
        data=copy.deepcopy(CACHE); private={k:{'verified':v.get('verified'),'transport':v.get('transport')} for k,v in PRIVATE.items()}
        catalog=[{k:m.get(k) for k in ('id','size_bytes','layers')} for m in PROFILE_CACHE.values() if isinstance(m,dict)]
        log=list(LLM_REQUESTS); timers=copy.deepcopy(UI_STATE['timers']); herdr=copy.deepcopy(UI_STATE['herdr'])
        notices=[{k:v for k,v in n.items() if k!='_mono'} for n in UI_NOTICES if now-n['_mono']<90]
        fired=UI_STATE['thermal_fired']; fired_at=UI_STATE['thermal_last']; history,total=ui_history(data.get('devices',[]))
        ble=copy.deepcopy(BLE['view']); screen_rule=UI_SETTINGS.get('screenOn',False); tasks=[dict(x) for x in UI_TASKS]; latency={k:round(v[0],1) for k,v in UI_STATE['latency'].items() if now-v[1]<2700}; fit=copy.deepcopy(UI_STATE.get('fit') or {}); copies=copy.deepcopy(UI_STATE.get('copies') or {})
    # The page says 'gebremst' only for phones the rule looks after.
    unwatched=front_skip() if screen_rule else None
    for d in data.get('devices',[]):
        if unwatched is None or d.get('id') in unwatched: d.pop('_front',None)
    control=None
    if CONTROL is not None: control={'state':CONTROL.data.get('state'),'instance_id':CONTROL.data.get('instance_id'),'plan':public_plan(CONTROL.data.get('plan')),'error':CONTROL.data.get('error')}
    done=[r for r in log if r['status']=='done'][:5]
    pool=POOL.public() if POOL is not None else None; spread=BALANCER.snapshot()
    if pool and pool['state']!='stopped':
        # While copies run, the figures come from the balancer that actually routes the requests.
        lb={k:spread[k] for k in ('strategy','rps','latencyMs','queue','shares','tokensPerSecond','copies')}
    else: lb={'strategy':spread['strategy'],'rps':round(sum(1 for r in log if now-r['_mono']<60)/60,2),'latencyMs':round(sum(r['ms'] for r in done)/len(done)) if done else 0,'queue':0}
    reconnect=next((t for t in timers if t['id']=='phone-fleet-reconnect.timer'),None); healed=APP_KEEPER.totals(); fronted=FRONT_KEEPER.totals()
    rules=[{'id':'thermal','title':'Hitzeschutz','when':'ein Handy den Wärmestatus „schwer“ meldet','then':'bekommt keinen Modellanteil, bis es abgekühlt ist','on':True,'fired':fired,'lastTime':fired_at},
        {'id':'battery','title':'Akkuschutz','when':'der Akku unter '+str(BATTERY_HOLD_PERCENT)+' % fällt und das Handy nicht lädt','then':'bekommt keinen Modellanteil, bis es wieder lädt','on':UI_SETTINGS['battery'],'fired':BATTERY['fired'],'lastTime':BATTERY['last']},
        {'id':'failover','title':'Selbstheilung','when':'WLAN-ADB oder ein Worker ausfällt','then':'neu verbinden und Worker wieder starten','on':bool(reconnect and reconnect['on']),'fired':healed['attempts'],'lastTime':ui_contract.clock(healed['last_attempt_at'])},
        {'id':'radioAwake','title':'Funk wachhalten','when':'ein verteiltes Modell Tokens erzeugt','then':'hält ein leichter Datenstrom das WLAN der beteiligten Handys wach','on':UI_SETTINGS['radioAwake'],'fired':KEEPALIVE['fired'],'lastTime':KEEPALIVE['last']},
        {'id':'screenOn','title':'Volle Leistung','when':'ein Handy den Bildschirm ausschaltet oder die Cluster-App nicht vorne ist','then':'Bildschirm dunkel gestellt an und App nach vorn, sonst bremst Android die Kerne','on':UI_SETTINGS.get('screenOn',False),'fired':fronted['attempts'],'lastTime':ui_contract.clock(fronted['last_attempt_at'])},
        {'id':'deepThink','title':'Gründlich nachdenken','when':'eine Frage an ein Modell mit Denkphase geht (Qwythos, Inkling)','then':'denkt es erst nach: bei kniffligen Aufgaben genauer, sonst rund zehnmal langsamer','on':UI_SETTINGS.get('deepThink',False),'fired':0,'lastTime':''},
        {'id':'quickRoute','title':'Schnelle Weiche','when':'eine kurze, einfache Frage kommt, während ein kleines Modell als Kopien und ein großes aufgeteilt läuft (oder umgekehrt)','then':'antwortet das kleine, schnelle Modell; alles andere geht an das große','on':UI_SETTINGS.get('quickRoute',False),'fired':QUICK_ROUTE['fired'],'lastTime':QUICK_ROUTE['last']}]
    services=service_view(); everyone=[d['id'] for d in data.get('devices',[]) if isinstance(d,dict) and d.get('state')!='pending']
    extras={'containers':services['containers'],'apps':services['apps'],'programs':[dict(p,hosts=ui_contract.host_list(p['hosts'],everyone)) for p in services['programs']],'fit':fit,'solo':list(UI_SETTINGS['solo']),'control':control,'catalog':sorted(catalog,key=lambda m:str(m.get('id'))),'requests':[{k:v for k,v in r.items() if k!='_mono'} for r in log],'schedule':timers,'herdr':herdr,'rules':rules,'alerts':notices,
        'mesh':{'rows':link_summary(data.get('devices',[]),private,ble),'latency':latency},'ble':ble,'history':history,'total':total,'tasks':(tasks+services['tasks'])[:16],
        'lb':lb,'pool':pool,'copies':copies,'labels':device_labels(),'front':FRONT_KEEPER.records() if UI_SETTINGS.get('screenOn',False) else None,
        'unavailable':['heal','discovery']+([] if AGENT is not None else ['containers','catalog'])}
    return ui_contract.build(data,extras)

def run_console(command,targets):
    argv=SHELL_COMMANDS.get(command)
    if command=='docker ps':
        rows=service_view()['containers']
        listing='\n'.join('%-18s %-34s %-6s %s'%(str(c['name'])[:18],str(c['image'])[:34],'läuft' if c['running'] else 'steht',' '.join(c['hosts']) or '–') for c in rows) or 'Kein Dienst eingerichtet.'
        return [{'type':'shell.output','host':'','text':listing,'done':False},{'type':'shell.output','done':True}]
    if argv is None:
        return [{'type':'shell.output','host':'','text':'Nicht ausgeführt. Die Konsole kennt nur feste Lesebefehle: '+', '.join(sorted(SHELL_COMMANDS)),'done':False},{'type':'shell.output','done':True}]
    with MUTEX:
        known={d['id']:(d.get('reservation') or {}).get('state') for d in CACHE['devices']}; private={k:(v.get('verified'),v.get('transport')) for k,v in PRIVATE.items()}
    names=[n for n in targets if n in known][:32]
    def one(name):
        verified,transport=private.get(name,(False,None))
        if known[name] in ('busy','uncertain'): return name,'übersprungen: Gerät ist gerade reserviert'
        if not verified or not transport: return name,'nicht erreichbar'
        try: text=adb_run(transport,*argv,timeout=6)
        except subprocess.TimeoutExpired: return name,'keine Antwort innerhalb von 6 s'
        except (OSError,ValueError,subprocess.SubprocessError): return name,'Befehl fehlgeschlagen'
        lines=text.replace('\r','').rstrip('\n').split('\n')
        return name,'\n'.join(lines[:40])[:4000] or '(keine Ausgabe)'
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool: results=list(pool.map(one,names))
    return [{'type':'shell.output','host':n,'text':text,'done':False} for n,text in results]+[{'type':'shell.output','done':True}]

SERVICE_ACTIONS=('app.install','app.remove','container.toggle','container.remove','container.restart','container.scale','container.migrate','container.update','container.autostart')
SERVICE_ERRORS={'unknown_service':'Diesen Dienst gibt es nicht (mehr).','service_exists':'Der Dienst ist schon eingerichtet.','unknown_catalog_entry':'Diesen Eintrag gibt es nicht.',
    'phones_are_fixed':'Der Dienst hat feste Handys; die Zahl der Replikate lässt sich nur bei freier Platzwahl ändern.','invalid_move':'Umzug nicht möglich: Quelle oder Ziel passt nicht.',
    'not_installed':'Der Eintrag ist nicht eingerichtet.','service_is_being_removed':'Der Dienst wird gerade entfernt.','nothing_to_update':'Für diese Art Dienst gibt es kein Update.',
    'invalid_replicas':'Erlaubt sind 1 bis 8 Replikate.','too_many_services':'Zu viele Dienste.','unknown_file':'Die Datei dazu fehlt auf dem Steuerrechner.'}
def service_view():
    # Services on the phones as the page shows them; empty when their state cannot be read.
    if AGENT is None: return {'containers':[],'programs':[],'apps':[],'tasks':[]}
    try: return AGENT.services.page()
    except (OSError,ValueError,KeyError,TypeError): return {'containers':[],'programs':[],'apps':[],'tasks':[]}
def service_action(kind,payload):
    # A click on the page's service or catalogue controls. Returns a sentence for the operator when it was not done.
    if AGENT is None: return 'Die Dienste-Verwaltung läuft nicht.'
    services=AGENT.services; ident=payload.get('id'); who='operator'
    if not isinstance(ident,str) or len(ident)>64: return 'Ungültige Angabe.'
    try:
        if kind=='app.install':
            target=payload.get('target','auto'); replicas=payload.get('replicas',1)
            if not isinstance(target,str) or type(replicas) is not int: return 'Ungültige Angabe.'
            services.catalog_install(ident,who,target,min(8,max(1,replicas)))
        elif kind=='app.remove': services.catalog_remove(ident,who)
        elif kind=='container.toggle': services.set_running(ident,payload.get('on') is True,who)
        elif kind=='container.remove': services.remove(ident,who)
        elif kind=='container.restart': services.restart(ident,who)
        elif kind=='container.scale': services.scale(ident,payload.get('replicas'),who)
        elif kind=='container.migrate': services.migrate(ident,payload.get('from'),payload.get('to'),who)
        elif kind=='container.update': services.update(ident,who)
        else: services.set_autostart(ident,payload.get('on'),who)
    except agent_api.workloads.WorkloadError as exc: return SERVICE_ERRORS.get(str(exc),'Nicht ausgeführt: '+(safe_label(str(exc)) or 'unbekannter Grund'))
    except (OSError,TimeoutError): return 'Der Zustand der Dienste ließ sich nicht schreiben.'
    return None
def model_phones():
    # Phones that carry a model right now; a new service prefers the others.
    names=set()
    if CONTROL is not None and CONTROL.data.get('state') in ('starting','active'): names.update(a['device_id'] for a in (CONTROL.data.get('plan') or {}).get('assignments') or [] if isinstance(a,dict) and isinstance(a.get('device_id'),str))
    if POOL is not None and POOL.data.get('state') not in (None,'stopped'): names.update(POOL.data.get('members') or {})
    return names
def init_agent_api():
    global AGENT
    try: AGENT=agent_api.build(ROOT,REG,lock,'dashboard',busy=model_phones,cluster_up=lambda: True)
    except (OSError,ValueError,TypeError,AttributeError) as exc:
        AGENT=None; print('agent interface unavailable: '+type(exc).__name__,file=sys.stderr)

UI_PENDING={
    'discovery.accept':'Neue Handys werden nach dem Anstecken geprüft und aufgenommen.','discovery.dismiss':'Kein erkanntes Gerät offen.','discovery.rescan':'Die Suche läuft dauerhaft.'}

class BoundedHTTPServer(ThreadingHTTPServer):
    daemon_threads=True
    def __init__(self,*args):
        super().__init__(*args); self.slots=threading.BoundedSemaphore(32)
    def process_request(self,request,address):
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request); return
        try: super().process_request(request,address)
        except BaseException:
            self.slots.release(); raise
    def process_request_thread(self,request,address):
        try: super().process_request_thread(request,address)
        finally: self.slots.release()

def benchmark_battery_safe(samples):
    return isinstance(samples,list) and bool(samples) and all(isinstance(item,dict) and type(item.get('battery_percent')) is int and 20<=item['battery_percent']<=100 for item in samples)
def benchmark_thermal_safe(samples):
    if not isinstance(samples,list) or not samples: return False
    for item in samples:
        if not isinstance(item,dict): return False
        status=item.get('thermal_status')
        if type(status) is int and 0<=status<3: continue
        if status is None and legacy_thermal.public_observation_is_admissible(item.get('thermal_guard'),datetime.datetime.now(datetime.timezone.utc)): continue
        return False
    return True

class Handler(BaseHTTPRequestHandler):
    def setup(self):
        super().setup(); self.connection.settimeout(10)
    server_version='PhoneDashboard'; sys_version=''
    def log_message(self,*args): pass
    def end_headers(self):
        # A chat the switch "simple question -> fast model" decided says so in two headers, once.
        note=self.__dict__.pop('route_note',None)
        if note:
            self.send_header('X-Cluster-Route',note['kind']+'; '+note['reason'])
            if note.get('model'): self.send_header('X-Cluster-Model',note['model'])
        super().end_headers()
    def reply(self,status,data):
        b=json.dumps(data,allow_nan=False,separators=(',',':')).encode(); self.send_response(status); self.send_header('Content-Type','application/json; charset=utf-8'); self.send_header('Cache-Control','no-store'); self.send_header('Content-Length',str(len(b))); self.end_headers(); self.wfile.write(b)
    def allowed(self):
        try: return self.headers.get('Host','') in HOSTS and any(ipaddress.ip_address(self.client_address[0]) in n for n in PEERS)
        except ValueError: return False
    def from_page_or_agent(self):
        # A change comes from the page itself (same origin) or from an agent that names itself.
        if self.headers.get_content_type()!='application/json': return False
        if self.headers.get('Origin') in ('http://'+self.headers.get('Host',''),'https://'+self.headers.get('Host','')): return True
        actor=AGENT.actor(self.headers) if AGENT is not None else None
        if actor is not None: AGENT.note(actor,None,'POST '+self.path.split('?',1)[0],'accepted')
        return actor is not None
    def agent_request(self,method):
        if AGENT is None: return self.reply(503,{'error':'agent_interface_unavailable'})
        try: length=int(self.headers.get('Content-Length','0'))
        except ValueError: return self.reply(400,{'error':'invalid_request'})
        self.connection.settimeout(60)
        status,body=AGENT.handle(method,self.path,self.headers,length,self.rfile)
        agent_api.send(self,status,body)
    def do_GET(self):
        if not self.allowed(): return self.reply(403,{'error':'forbidden'})
        p=urlsplit(self.path)
        if p.path==agent_api.PREFIX or p.path.startswith(agent_api.PREFIX+'/'): return self.agent_request('GET')
        if p.path=='/api/health': return self.reply(200,{'status':'ok','schema_version':1})
        if p.path=='/api/cluster/benchmark/capabilities':
            return self.reply(200,{'schema_version':1,'managed_only':True,'single_device':True,'max_tokens':128,'seed':1,'temperature':0,'actual_prompt_tokens':True,'actual_output_tokens':True,'prefill_decode_timings':True,'runtime_fingerprint':True,'exclusive_managed_lease':True,'instance_fence':True,'participant_telemetry':True,'start_operation_budget_seconds':1200,'start_client_timeout_seconds':1260,'start_deadline_semantics':'cooperative_monotonic','catalog_timeout_seconds':60})
        if p.path=='/api/cluster/coordinator-tuning':
            q=parse_qs(p.query); names=q.get('device_id',[])
            if CONTROL is None or len(names)!=1 or not isinstance(names[0],str) or not names[0]: return self.reply(400,{'error':'invalid_query'})
            try: return self.reply(200,CONTROL.coordinator_tuning_capability(names[0]))
            except (OSError,ValueError,TypeError): return self.reply(409,{'error':'unavailable_or_invalid'})
        if p.path=='/api/cluster/catalog':
            try: return self.reply(200,{'models':cluster_catalog()})
            except (OSError,ValueError): return self.reply(503,{'error':'controller_unavailable'})
        if p.path=='/api/cluster/state':
            if CONTROL is None: return self.reply(503,{'error':'controller_unavailable'})
            with MUTEX: runtime=copy.deepcopy(CACHE.get('cluster',{}))
            return self.reply(200,{'state':CONTROL.data.get('state','unknown'),'instance_id':CONTROL.data.get('instance_id'),'plan':public_plan(CONTROL.data.get('plan')),'error':CONTROL.data.get('error'),'runtime':runtime})
        if p.path=='/api/snapshot':
            with MUTEX: data=copy.deepcopy(CACHE)
            for d in data['devices']:
                for key in [k for k in d if k.startswith('_')]: d.pop(key)
            return self.reply(200,data)
        if p.path=='/api/ui/snapshot': return self.reply(200,ui_snapshot())
        if p.path=='/api/pool/state':
            if POOL is None: return self.reply(503,{'error':'controller_unavailable'})
            return self.reply(200,{'pool':POOL.public(),'lb':BALANCER.snapshot(),'slots_per_copy':POOL_SLOTS_PER_COPY})
        if p.path=='/api/pool/plan':
            q=parse_qs(p.query); name=q.get('model',[''])[0]
            if CORE is None or not CORE.NAME.fullmatch(name): return self.reply(400,{'error':'invalid_query'})
            try: fits,left=replica_candidates(name)
            except ValueError as exc: return self.reply(409,{'error':str(exc) if str(exc) in POOL_ERRORS else 'invalid_query'})
            return self.reply(200,{'model_id':name,'copies':[{'device_id':x['id'],'estimated_bytes':x['need_bytes'],'tokens_per_second':round(x['rate'],2) if x['rate'] else None,'measured':x['measured']} for x in fits],'left_out':left})
        if p.path=='/api/ui/autoplan':
            q=parse_qs(p.query); name=q.get('model',[''])[0]
            try:
                ctx=int(q.get('ctx',[str(AUTO_CONTEXT_TOKENS)])[0])
                if CORE is None or not CORE.NAME.fullmatch(name) or not 128<=ctx<=131072: raise ValueError('invalid_query')
                request,basis=auto_model_request(name,ctx)
            except ValueError as exc: return self.reply(409,{'error':str(exc) if str(exc) in MODEL_ERRORS else 'invalid_query'})
            return self.reply(200,{'request':request,'basis':basis})
        if p.path=='/api/history':
            q=parse_qs(p.query); dev=q.get('device',[''])[0]; m=q.get('metric',[''])[0]
            try: hours=int(q.get('hours',['24'])[0])
            except ValueError: hours=0
            with MUTEX:
                if dev not in [x['id'] for x in CACHE['devices']] or m not in UNITS or not 1<=hours<=24: return self.reply(400,{'error':'invalid_query'})
                points=[{'observed_at':s,'value':v} for t,s,v in HISTORY[(dev,m)] if t>=time.time()-hours*3600]
            return self.reply(200,{'schema_version':1,'device':dev,'metric':m,'unit':UNITS[m],'points':points})
        files={'/':'index.html','/index.html':'index.html','/live.js':'live.js','/classic':'classic.html','/classic/':'classic.html','/app.js':'app.js','/upgrade.js':'upgrade.js','/style.css':'style.css','/manrope.woff2':'manrope.woff2'}
        if p.path in files:
            try: b=(STATIC/files[p.path]).read_bytes()
            except OSError: return self.reply(404,{'error':'not_found'})
            self.send_response(200); self.send_header('Content-Type',{'html':'text/html; charset=utf-8','js':'text/javascript; charset=utf-8','css':'text/css; charset=utf-8','woff2':'font/woff2'}[files[p.path].rsplit('.',1)[1]]); self.send_header('Content-Length',str(len(b))); self.send_header('Cache-Control','no-store'); self.end_headers(); self.wfile.write(b); return
        return self.reply(404,{'error':'not_found'})
    def do_POST(self):
        global RATE_SAVE_STATUS
        if not self.allowed(): return self.reply(403,{'error':'forbidden'})
        if self.path.split('?',1)[0]==agent_api.PREFIX or self.path.startswith(agent_api.PREFIX+'/'): return self.agent_request('POST')
        if self.path=='/api/cluster/benchmark': return self.benchmark_post()
        if self.path in ('/api/cluster/plan','/api/cluster/start','/api/cluster/stop','/api/cluster/recover'): return self.cluster_post()
        if self.path=='/api/ui/action': return self.ui_action()
        if self.path in ('/api/pool/start','/api/pool/stop'): return self.pool_post()
        if self.path!='/api/chat': return self.reply(404,{'error':'not_found'})
        if not self.from_page_or_agent(): return self.reply(403,{'error':'forbidden'})
        try:
            size=int(self.headers.get('Content-Length','0'))
            if not 1<=size<=16384: raise ValueError()
            req=json.loads(self.rfile.read(size)); messages=req['messages']; name=req['device_id']; temperature=req.get('temperature')
            # 'think' in the request overrides the page's rule; with thinking the answer needs room behind the thoughts.
            think=req.get('think',UI_SETTINGS.get('deepThink',False)); limit=req.get('max_tokens',512 if think is True else 128); self.think=think
            route=req.get('route')
            if type(think) is not bool or route not in (None,'fixed','auto'): raise ValueError()
            if set(req)-{'device_id','messages','max_tokens','temperature','think','route'} or not isinstance(name,str) or not isinstance(messages,list) or not 1<=len(messages)<=20 or type(limit)!=int or not 1<=limit<=512: raise ValueError()
            if temperature is not None and (type(temperature) not in (int,float) or not math.isfinite(temperature) or not 0<=temperature<=2): raise ValueError()
            if any(not isinstance(x,dict) or set(x)!={'role','content'} or x['role'] not in ('system','user','assistant') or not isinstance(x['content'],str) or not x['content'].strip() or len(x['content'])>8000 for x in messages): raise ValueError()
        except (ValueError,KeyError,TypeError,json.JSONDecodeError): return self.reply(400,{'error':'invalid_request'})
        name,self.route_note=quick_route_target(name,messages,route)
        if POOL is not None and POOL.data.get('state')=='active' and name in POOL.data.get('members',{}): return self.pool_chat(messages,limit,temperature)
        if not CHAT.acquire(blocking=False): return self.reply(409,{'error':'busy'})
        if not CLUSTER_OP_LOCK.acquire(blocking=False):
            CHAT.release(); return self.reply(409,{'error':'busy'})
        borrowed=[]
        claims=[]; complete=False; accepted=False; stream=False; headers_sent=False; request_rate=None; monitor_stop=threading.Event()
        started=time.monotonic(); produced=0; reported=None; failed=False
        try:
            with MUTEX:
                participants=copy.deepcopy(PRIVATE)
                p=participants.get(name)
                d=next((copy.deepcopy(x) for x in CACHE['devices'] if x['id']==name),None)
            try:
                if CONTROL and CONTROL.data.get('state')=='active':
                    selected,borrowed=borrow_when_cool(name)
                else:
                    if not p or not d or not p['verified'] or not p['eligible'] or not p['model'] or d['state']!='online': return self.reply(409,{'error':'unavailable'})
                    claims,selected=claim_members(name,p['model'],participants)
            except (ValueError,TimeoutError,OSError,subprocess.SubprocessError) as exc:
                # The reason is the check that refused (a short code from the cluster adapter), never free text.
                reason=(safe_label(str(exc)) if isinstance(exc,ValueError) and re.fullmatch(r'[a-z0-9_]{1,60}',str(exc)) else None) or type(exc).__name__
                return self.reply(409,{'error':'unavailable_or_busy','reason':reason})
            with MUTEX: ACTIVE_CHATS.update([serial for serial,token in claims]+borrowed)
            host=selected['transport'].rsplit(':',1)[0]
            stream='text/event-stream' in self.headers.get('Accept','')
            payload=json.dumps(chat_body(selected['model'],messages,limit,stream,temperature,getattr(self,'think',False))).encode()
            request=urllib.request.Request(f'http://{host}:{selected["ports"]["api"]}/v1/chat/completions',data=payload,headers={'Content-Type':'application/json'})
            deadline=time.monotonic()+120
            with phone_open(request,timeout=10,deadline=deadline) as upstream:
                accepted=True
                response=upstream.response if isinstance(upstream,TimedPhoneResponse) else upstream
                sock=response.fp.raw._sock
                threading.Thread(target=monitor_disconnect,args=(self.connection,sock,monitor_stop),daemon=True).start()
                if stream:
                    self.send_response(200); self.send_header('Content-Type','text/event-stream; charset=utf-8'); self.send_header('Cache-Control','no-store'); self.end_headers(); headers_sent=True
                    total=0
                    for line in iter_sse_lines(upstream):
                        if time.monotonic()>deadline: raise TimeoutError()
                        if not line.startswith(b'data: '): continue
                        raw=line[6:].strip()
                        if raw==b'[DONE]': complete=True; break
                        event=json.loads(raw); request_rate=final_rate(event) or request_rate; reported=final_tokens(event) or reported; choices=event.get('choices',[])
                        delta=choices[0].get('delta',{}).get('content') if choices else None
                        if isinstance(delta,str) and delta: produced+=1; self.wfile.write(('data: '+json.dumps({'delta':delta})+'\n\n').encode()); self.wfile.flush()
                    if not complete: raise ValueError()
                    self.wfile.write(b'data: {"done":true}\n\n'); self.wfile.flush()
                else:
                    raw=upstream.read(1048577)
                    if len(raw)>1048576 or time.monotonic()>deadline: raise TimeoutError()
                    obj=json.loads(raw); request_rate=final_rate(obj); reported=final_tokens(obj); content=obj['choices'][0]['message']['content']
                    if not isinstance(content,str): raise ValueError()
                    complete=True; self.reply(200,{'device_id':name,'model':Path(selected['model']).name,'content':content})
        except (BrokenPipeError,ConnectionResetError): pass
        except Exception as e:
            failed=True
            try:
                if headers_sent: self.wfile.write(b'data: {"error":"upstream_error"}\n\n'); self.wfile.flush()
                else: self.reply(504 if isinstance(e,(TimeoutError,socket.timeout)) else 502,{'error':'upstream_timeout' if isinstance(e,(TimeoutError,socket.timeout)) else 'upstream_error'})
            except OSError: pass
        finally:
            monitor_stop.set()
            if complete and request_rate is not None:
                item={'model':Path(selected['model']).name,'rate':request_rate,'at':now(),
                    'identity_hash':hashlib.sha256(selected['identity']['serial'].encode()).hexdigest(),'topology_hash':selected['topology_hash'],'generation_hash':selected['generation_hash']}
                with MUTEX:
                    LAST_RATE[name]=item
                    try: save_last_rates(LAST_RATE); RATE_SAVE_STATUS='ok'
                    except (OSError,ValueError): RATE_SAVE_STATUS='error'
            if accepted: record_llm_request(name,selected['model'],reported if reported is not None else (produced or None),(time.monotonic()-started)*1000,request_rate if complete else None,'done' if complete else ('error' if failed else 'stopped'))
            settle_claims(claims,complete,accepted,host if claims else None,selected['ports']['api'] if claims else 8080)
            with MUTEX: ACTIVE_CHATS.difference_update([serial for serial,token in claims]+borrowed)
            CLUSTER_OP_LOCK.release()
            CHAT.release()
    def client_gone(self):
        try:
            readable,_,_=select.select([self.connection],[],[],0)
            return bool(readable) and self.connection.recv(1,socket.MSG_PEEK)==b''
        except (OSError,ValueError): return True
    def relay_copy(self,member,payload,stream,state,deadline):
        # One attempt on one copy. Nothing is sent to the client before the first token, so an
        # attempt that fails earlier can be repeated on another copy without the client noticing.
        request=urllib.request.Request(f'http://{member["host"]}:{member["port"]}/v1/chat/completions',data=payload,headers={'Content-Type':'application/json'})
        monitor_stop=threading.Event(); opened=[]
        def connected(sock):
            # Known from the first moment: a plain (non-streamed) answer sends nothing, not even
            # headers, until generation has finished, and must still be cut if its copy goes away.
            opened.append(sock)
            with POOL_SOCKETS_LOCK: POOL_SOCKETS.setdefault(member['id'],set()).add(sock)
            threading.Thread(target=monitor_disconnect,args=(self.connection,sock,monitor_stop),daemon=True).start()
        try:
            with phone_open(request,timeout=10,deadline=deadline,connected=connected) as upstream:
                if not stream:
                    raw=upstream.read(1048577)
                    if len(raw)>1048576 or time.monotonic()>deadline: raise TimeoutError()
                    obj=json.loads(raw); content=obj['choices'][0]['message']['content']
                    if not isinstance(content,str): raise ValueError()
                    state.update(rate=final_rate(obj),tokens=final_tokens(obj),content=content,complete=True); return
                for line in iter_sse_lines(upstream):
                    if time.monotonic()>deadline: raise TimeoutError()
                    if not line.startswith(b'data: '): continue
                    raw=line[6:].strip()
                    if raw==b'[DONE]': state['complete']=True; break
                    event=json.loads(raw); state['rate']=final_rate(event) or state['rate']; state['tokens']=final_tokens(event) or state['tokens']; choices=event.get('choices',[])
                    delta=choices[0].get('delta',{}).get('content') if choices else None
                    if isinstance(delta,str) and delta:
                        try:
                            if not state['sent']:
                                self.send_response(200); self.send_header('Content-Type','text/event-stream; charset=utf-8'); self.send_header('Cache-Control','no-store'); self.end_headers(); state['sent']=True
                            state['produced']+=1; self.wfile.write(('data: '+json.dumps({'delta':delta})+'\n\n').encode()); self.wfile.flush()
                        except OSError as exc: raise ClientGone() from exc
                if not state['complete']: raise ValueError()
        finally:
            monitor_stop.set()
            with POOL_SOCKETS_LOCK:
                for sock in opened: POOL_SOCKETS.get(member['id'],set()).discard(sock)
    def pool_chat(self,messages,limit,temperature):
        model=(POOL.data.get('model') or {}).get('id') or ''; stream='text/event-stream' in self.headers.get('Accept','')
        payload=json.dumps(chat_body(model,messages,limit,stream,temperature,getattr(self,'think',False))).encode(); tried=set(); started=time.monotonic(); name=None
        state={'sent':False,'complete':False,'rate':None,'tokens':None,'produced':0,'content':None}; problem=None
        while True:
            try: name=BALANCER.acquire(timeout=POOL_QUEUE_SECONDS,skip=tried)
            except balancer.Busy as exc: problem=problem or (503,'pool_'+str(exc)); break
            member=next((m for m in POOL.ready() if m['id']==name),None); began=time.monotonic(); problem=None
            try:
                if member is None: raise OSError('copy_gone')
                # Slow phones need longer than fast ones; half a token per second is the floor.
                self.relay_copy(member,payload,stream,state,began+min(600,90+2*limit))
            except ClientGone: problem=(None,'client_gone')
            # Everything else happened on the phone's side, including a connection that was reset or cut.
            except Exception as exc: problem=(504,'upstream_timeout') if isinstance(exc,(TimeoutError,socket.timeout)) else (502,'upstream_error')
            BALANCER.release(name,seconds=time.monotonic()-began,tokens=state['tokens'] if state['tokens'] is not None else (state['produced'] or None),rate=state['rate'] if state['complete'] else None,ok=state['complete'])
            if state['complete'] or state['sent'] or problem[0] is None: break
            # Nothing reached the client yet: this copy sits out until the next health round.
            tried.add(name); BALANCER.mark(name,healthy=False)
            # Another copy takes over, unless the wait is already used up or nobody is listening any more.
            if problem[0]==504 or len(tried)>=3 or self.client_gone(): break
        if name is not None and (state['complete'] or state['sent'] or problem):
            record_llm_request(name,model,state['tokens'] if state['tokens'] is not None else (state['produced'] or None),(time.monotonic()-started)*1000,state['rate'] if state['complete'] else None,'done' if state['complete'] else ('stopped' if problem and problem[0] is None else 'error'))
        try:
            if state['complete'] and not stream: return self.reply(200,{'device_id':name,'model':model,'content':state['content']})
            if state['complete']:
                if not state['sent']:
                    self.send_response(200); self.send_header('Content-Type','text/event-stream; charset=utf-8'); self.send_header('Cache-Control','no-store'); self.end_headers()
                self.wfile.write(b'data: {"done":true}\n\n'); self.wfile.flush(); return
            if problem and problem[0] is None: return
            if state['sent']: self.wfile.write(b'data: {"error":"upstream_error"}\n\n'); self.wfile.flush()
            else: self.reply(*((problem[0],{'error':problem[1]}) if problem else (502,{'error':'upstream_error'})))
        except OSError: pass
    def pool_post(self):
        if not self.from_page_or_agent(): return self.reply(403,{'error':'forbidden'})
        try:
            size=int(self.headers.get('Content-Length','0'))
            if not 1<=size<=4096: raise ValueError()
            req=json.loads(self.rfile.read(size))
            if not isinstance(req,dict) or set(req)-{'model_id','copies'} or not isinstance(req.get('model_id'),str): raise ValueError()
            copies=req.get('copies')
            if copies is not None and (self.path.endswith('/stop') or type(copies) is not int): raise ValueError()
        except (ValueError,TypeError,json.JSONDecodeError): return self.reply(400,{'error':'invalid_request'})
        problem=start_pool_job('start' if self.path.endswith('/start') else 'stop',req['model_id'],copies)
        if problem: return self.reply(409,{'error':'refused','reason':problem})
        return self.reply(202,{'accepted':True})
    def ui_action(self):
        if not self.from_page_or_agent(): return self.reply(403,{'error':'forbidden'})
        try:
            size=int(self.headers.get('Content-Length','0'))
            if not 1<=size<=16384: raise ValueError()
            req=json.loads(self.rfile.read(size)); kind=req['type']; payload=req.get('payload',{})
            if set(req)-{'type','payload'} or not isinstance(kind,str) or not isinstance(payload,dict): raise ValueError()
        except (ValueError,KeyError,TypeError,json.JSONDecodeError): return self.reply(400,{'error':'invalid_request'})
        if kind=='shell.run':
            command=payload.get('cmd'); targets=payload.get('targets')
            if not isinstance(command,str) or len(command)>200 or not isinstance(targets,list) or any(not isinstance(x,str) for x in targets): return self.reply(400,{'error':'invalid_request'})
            return self.reply(200,run_console(' '.join(command.split()),targets))
        if kind in ('model.load','model.unload','herdr.send'):
            problem=herdr_send(payload.get('text')) if kind=='herdr.send' else start_model_job(kind.split('.')[1],payload.get('id'))
            if problem: ui_notice(problem,'warn'); return self.reply(200,[{'type':'notice','text':problem}])
            return self.reply(200,[])
        if kind=='lb.setStrategy':
            problem=set_strategy(payload.get('strategy'))
            if problem: ui_notice(problem,'warn'); return self.reply(200,[{'type':'notice','text':problem}])
            return self.reply(200,[])
        if kind in ('rule.toggle','schedule.toggle','device.setMode','model.setMode','device.failTest'):
            ident=payload.get('id')
            if not isinstance(ident,str) or len(ident)>128: return self.reply(400,{'error':'invalid_request'})
            if kind=='device.setMode': problem=set_device_mode(ident,payload.get('mode'))
            elif kind=='device.failTest': problem=fail_test(ident)
            elif kind=='model.setMode': problem=set_model_mode(ident,payload.get('mode'))
            elif kind=='rule.toggle': problem=set_rule(ident,payload.get('on'))
            else: problem=set_timer(ident,payload.get('on')) if type(payload.get('on')) is bool else 'Ungültiger Schaltzustand.'
            if problem: ui_notice(problem,'warn'); return self.reply(200,[{'type':'notice','text':problem}])
            return self.reply(200,[])
        if kind in SERVICE_ACTIONS:
            problem=service_action(kind,payload)
            if problem: ui_notice(problem,'warn'); return self.reply(200,[{'type':'notice','text':problem}])
            return self.reply(200,[])
        if kind in UI_PENDING:
            ui_notice(UI_PENDING[kind]); return self.reply(200,[{'type':'notice','text':UI_PENDING[kind]}])
        return self.reply(200,[])
    def cluster_post(self):
        if not self.from_page_or_agent(): return self.reply(403,{'error':'forbidden'})
        try:
            size=int(self.headers.get('Content-Length','0'))
            if not 1<=size<=16384: raise ValueError()
            req=json.loads(self.rfile.read(size))
            if not isinstance(req,dict): raise ValueError()
        except (ValueError,TypeError,json.JSONDecodeError): return self.reply(400,{'error':'invalid_request'})
        if CORE is None or CONTROL is None: return self.reply(503,{'error':'controller_unavailable'})
        if not CLUSTER_OP_LOCK.acquire(blocking=False): return self.reply(409,{'error':'busy'})
        start_deadline=time.monotonic()+1200 if self.path.endswith('/start') else None
        deadline_assigned=False
        try:
            if self.path in ('/api/cluster/plan','/api/cluster/start'):
                plan=make_cluster_plan(req)
                if self.path.endswith('/plan'): return self.reply(200,{'plan':public_plan(plan)})
                CONTROL.operation_deadline=start_deadline; deadline_assigned=True
                CONTROL._phase_budget(3)
                result=CORE.Controller(CONTROL).start(plan)
                return self.reply(200,{'state':result['state'],'instance_id':CONTROL.data.get('instance_id'),'plan':public_plan(result['plan'])})
            if self.path.endswith('/stop'):
                if set(req)-{'expected_instance_id'} or ('expected_instance_id' in req and (not isinstance(req['expected_instance_id'],str) or not req['expected_instance_id'])): return self.reply(400,{'error':'invalid_request'})
                if 'expected_instance_id' in req and req['expected_instance_id']!=CONTROL.data.get('instance_id'): return self.reply(409,{'error':'instance_mismatch'})
            elif req: return self.reply(400,{'error':'invalid_request'})
            if self.path.endswith('/recover'): result=CONTROL.recover_unstarted_claims()
            else: result=CORE.Controller(CONTROL).stop()
            return self.reply(200,result)
        except (ValueError,KeyError,TypeError) as exc:
            if self.path=='/api/cluster/plan' and str(exc)=='insufficient_per_node_memory': return self.reply(409,{'error':'insufficient_per_node_memory'})
            return self.reply(409,{'error':'unavailable_or_invalid'})
        except Exception: return self.reply(502,{'error':'operation_unconfirmed'})
        finally:
            if deadline_assigned: CONTROL.operation_deadline=None
            CLUSTER_OP_LOCK.release()
    def benchmark_post(self):
        if not self.from_page_or_agent(): return self.reply(403,{'error':'forbidden'})
        try:
            size=int(self.headers.get('Content-Length','0'))
            if not 1<=size<=1024: raise ValueError()
            req=json.loads(self.rfile.read(size))
            if not isinstance(req,dict) or set(req)-{'device_id','expected_instance_id','cache_profile'} or not {'device_id','expected_instance_id'}<=set(req) or not isinstance(req['device_id'],str) or not isinstance(req['expected_instance_id'],str) or not req['expected_instance_id']: raise ValueError()
            profile=req.get('cache_profile')
            if profile is not None and profile not in ('cache_cold','cache_repeat','cache_append'): raise ValueError()
        except (ValueError,TypeError,json.JSONDecodeError): return self.reply(400,{'error':'invalid_request'})
        if CONTROL is None or CORE is None: return self.reply(503,{'error':'controller_unavailable'})
        if not CLUSTER_OP_LOCK.acquire(blocking=False): return self.reply(409,{'error':'busy'})
        monitor_stop=threading.Event(); phase='preflight'; deadline=None
        try:
            if CONTROL.data.get('state')!='active': return self.reply(409,{'error':'unavailable'})
            if req['expected_instance_id']!=CONTROL.data.get('instance_id'): return self.reply(409,{'error':'instance_mismatch'})
            plan=CONTROL.load_active_plan()
            if plan.get('coordinator_device_id')!=req['device_id'] or type(plan.get('context_tokens')) is not int or plan['context_tokens']<256 or (profile is not None and plan['context_tokens']!=512): return self.reply(409,{'error':'unavailable'})
            selected,serials=CONTROL.borrow_chat(req['device_id'])
            try: before=sample_managed_telemetry(CONTROL)
            except (TimeoutError,socket.timeout): raise ValueError('preflight_telemetry_timeout') from None
            if not benchmark_battery_safe(before): return self.reply(409,{'error':'battery_insufficient'})
            if not benchmark_thermal_safe(before): return self.reply(409,{'error':'thermal_insufficient'})
            model=plan.get('model',{}); sha=model.get('sha256')
            if not isinstance(sha,str) or not re.fullmatch(r'[0-9a-f]{64}',sha): return self.reply(409,{'error':'unavailable'})
            prompt='Explain how a small garden changes through the seasons.'
            if profile is not None: prompt='A community garden is a shared place where people grow food, flowers, and herbs. In spring, gardeners prepare soil, plant seeds, water gently, and watch new leaves appear. In summer, sunlight supports vegetables while people remove weeds, protect insects, and collect ripe produce. In autumn, they save seeds, compost fallen leaves, and plan the next season. In winter, the beds rest while the group repairs tools, records observations, and chooses crops. Describe these seasonal changes clearly in German, using short connected sentences and mentioning soil, water, plants, people, weather, and harvest.'+(' Add one short sentence about rain.' if profile=='cache_append' else '')
            request_body={'prompt':prompt,'n_predict':128,'temperature':0,'seed':1,'cache_prompt':profile in ('cache_repeat','cache_append'),'ignore_eos':True,'stream':profile is not None}
            if profile is not None: request_body.update({'return_tokens':True,'return_progress':True})
            payload=json.dumps(request_body).encode()
            host=selected['transport'].rsplit(':',1)[0]; port=selected['ports']['api']
            request=urllib.request.Request(f'http://{host}:{port}/completion',data=payload,headers={'Content-Type':'application/json'})
            started=time.monotonic(); deadline=started+180
            phase='completion'
            with phone_open(request,timeout=10,deadline=deadline) as upstream:
                try: sock=upstream.response.fp.raw._sock
                except AttributeError: raise ValueError('socket_unavailable')
                threading.Thread(target=monitor_disconnect,args=(self.connection,sock,monitor_stop),daemon=True).start()
                if profile is not None:
                    result=cache_probe_sse(upstream,started,deadline,plan['context_tokens'])
                    if profile=='cache_cold' and result['prompt_reuse_tokens']!=0: raise ValueError('cold_cache_reported')
                    phase='postcheck'
                    CONTROL._require_runtime_identity(selected['transport'],selected['model'])
                    if CONTROL.data.get('state')!='active' or CONTROL.data.get('instance_id')!=req['expected_instance_id']: raise ValueError('runtime_changed')
                    try: after=sample_managed_telemetry(CONTROL)
                    except (TimeoutError,socket.timeout): raise ValueError('postcheck_timeout') from None
                    if not benchmark_battery_safe(after): raise ValueError('battery_postcheck_failed')
                    worker_proofs=CONTROL.confirm_borrowed_workers(req['device_id'],selected['worker_proofs']) if selected.get('worker_proofs') else []
                    result.update({'schema_version':1,'cache_profile':profile,'model_sha256':sha,'device_ids':[x['device_id'] for x in plan['assignments']],'wall_ms':(time.monotonic()-started)*1000,'runtime_fingerprint':selected['generation_hash'],'instance_id':req['expected_instance_id'],'telemetry_before':before,'telemetry_after':after,'worker_request_proof':worker_proofs})
                    return self.reply(200,result)
                raw=upstream.read(262145)
                if len(raw)>262144 or time.monotonic()>deadline: raise TimeoutError()
                obj=json.loads(raw); timings=obj.get('timings'); content=obj.get('content')
                if not isinstance(timings,dict) or not isinstance(content,str): raise ValueError('invalid_response')
                prompt_n=timings.get('prompt_n'); generated=timings.get('predicted_n'); prompt_ms=timings.get('prompt_ms'); decode_ms=timings.get('predicted_ms')
                if type(prompt_n) is not int or prompt_n<1 or type(generated) is not int or generated!=128 or prompt_n+generated>plan['context_tokens']: raise ValueError('invalid_timing')
                if any(type(x) not in (int,float) or not math.isfinite(x) or x<=0 for x in (prompt_ms,decode_ms)): raise ValueError('invalid_timing')
                phase='postcheck'
                CONTROL._require_runtime_identity(selected['transport'],selected['model'])
                if CONTROL.data.get('state')!='active' or CONTROL.data.get('instance_id')!=req['expected_instance_id']: raise ValueError('runtime_changed')
                try: after=sample_managed_telemetry(CONTROL)
                except (TimeoutError,socket.timeout): raise ValueError('postcheck_timeout') from None
                if not benchmark_battery_safe(after): raise ValueError('battery_postcheck_failed')
                worker_proofs=CONTROL.confirm_borrowed_workers(req['device_id'],selected['worker_proofs']) if selected.get('worker_proofs') else []
                result={'schema_version':1,'model_sha256':sha,'device_ids':[x['device_id'] for x in plan['assignments']],
                    'prompt_tokens':prompt_n,'output_tokens':generated,'prompt_ms':prompt_ms,'decode_ms':decode_ms,
                    'tokens_per_second':generated*1000/decode_ms,'wall_ms':(time.monotonic()-started)*1000,
                    'runtime_fingerprint':selected['generation_hash'],'instance_id':req['expected_instance_id'],'telemetry_before':before,'telemetry_after':after,'worker_request_proof':worker_proofs,'quality_sha256':hashlib.sha256(content.encode('utf8')).hexdigest()}
                return self.reply(200,result)
        except Exception as exc:
            code=str(exc)
            known=('preflight_status_timeout','preflight_status_unavailable','preflight_props_timeout','preflight_props_unavailable','preflight_telemetry_timeout','completion_timeout','postcheck_timeout','postcheck_unavailable')
            if code not in known and phase=='completion' and deadline is not None and time.monotonic()>=deadline: code='completion_timeout'
            elif code not in known and isinstance(exc,(TimeoutError,socket.timeout)): code={'preflight':'preflight_timeout','completion':'completion_timeout','postcheck':'postcheck_timeout'}[phase]
            elif code not in known and phase=='completion' and isinstance(exc,(BrokenPipeError,ConnectionResetError)): code='completion_unavailable'
            elif code not in known: code='benchmark_unconfirmed'
            try: self.reply(504 if code.endswith('timeout') else 502,{'error':code})
            except OSError: pass
        finally:
            monitor_stop.set(); CLUSTER_OP_LOCK.release()
    def do_OPTIONS(self): self.reply(405,{'error':'method_not_allowed'})
    def do_PUT(self):
        # Uploads and deletions exist only in the agents' interface.
        if self.allowed() and self.path.startswith(agent_api.PREFIX+'/'): return self.agent_request(self.command)
        self.reply(405,{'error':'method_not_allowed'})
    do_DELETE=do_PUT; do_PATCH=do_PUT

if __name__=='__main__':
    init_cluster_control()
    if CONTROL is not None and CONTROL.data.get('state')=='active': remember_model_preset(CONTROL.data.get('plan'))
    load_ui_settings()
    init_replica_pool()
    init_agent_api()
    LAST_RATE.update(load_last_rates())
    NAME_CACHE.update(load_names())
    addresses=os.environ.get('DASHBOARD_BIND','100.64.0.10,192.168.1.10').split(','); port=int(os.environ.get('DASHBOARD_PORT','47832'))
    if not addresses or any(not private_ip(ipaddress.ip_address(a)) or ipaddress.ip_address(a).is_unspecified for a in addresses) or HEADROOM<0: raise SystemExit('private bind and nonnegative reserve required')
    servers=[BoundedHTTPServer((address,port),Handler) for address in addresses]
    if CORE is not None: threading.Thread(target=profile_loop,daemon=True).start()
    threading.Thread(target=collect_loop,daemon=True).start()
    threading.Thread(target=ui_extras_loop,daemon=True).start()
    threading.Thread(target=keepalive_loop,daemon=True).start()
    threading.Thread(target=pool_watch_loop,daemon=True).start()
    threading.Thread(target=ble_loop,daemon=True).start()
    load_front_old(); threading.Thread(target=front_loop,daemon=True).start()
    if AGENT is not None: threading.Thread(target=AGENT.services.loop,daemon=True).start()
    for server in servers[1:]: threading.Thread(target=server.serve_forever,daemon=True).start()
    servers[0].serve_forever()




































