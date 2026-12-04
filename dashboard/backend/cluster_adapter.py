"""Private fleet adapter for the server-owned distributed-model controller."""
import contextlib, copy, hashlib, hmac, json, os, re, secrets, socket, subprocess, tempfile, time, urllib.error, urllib.request, uuid
from pathlib import Path

ACTOR_PREFIX='dashboard-cluster-'
class ClusterError(ValueError): pass
def endpoint_phase_error(phase,exc):
    timeout=isinstance(exc,(TimeoutError,socket.timeout)) or isinstance(getattr(exc,'reason',None),(TimeoutError,socket.timeout))
    return ClusterError(f'{phase}_timeout' if timeout else f'{phase}_unavailable')
def worker_request_proof(device,status):
    run=status.get('workerRunId'); blocks=status.get('workerObservedBlocks')
    if status.get('worker') is not True or type(status.get('workerClients')) is not int or status['workerClients']!=1: raise ClusterError('worker_participation_missing')
    try: run=str(uuid.UUID(run))
    except (ValueError,AttributeError,TypeError): raise ClusterError('worker_participation_malformed') from None
    version=status.get('workerComputeProofVersion'); count=status.get('workerComputeSuccessCount')
    if version is not None or count is not None:
        if type(version) is not int or type(version) is bool or version!=1 or type(count) is not int or type(count) is bool or not 0<=count<=2**53-1: raise ClusterError('worker_participation_malformed')
        if blocks is None: blocks=[]
        if not isinstance(blocks,list) or len(blocks)>4096 or any(type(x) is not int or not 0<=x<=65535 for x in blocks) or len(set(blocks))!=len(blocks): raise ClusterError('worker_participation_malformed')
        return {'device_id':device,'worker_run_id':run,'kind':'rpc_graph_success','observed_blocks':sorted(blocks),'graph_success_count_before':count}
    if not isinstance(blocks,list) or not blocks or len(blocks)>4096 or any(type(x) is not int or not 0<=x<=65535 for x in blocks) or len(set(blocks))!=len(blocks): raise ClusterError('worker_participation_malformed')
    return {'device_id':device,'worker_run_id':run,'kind':'repack_observed','observed_blocks':sorted(blocks)}

def sync_directory(path):
    if not hasattr(os,'O_DIRECTORY'): return
    fd=os.open(str(path),os.O_RDONLY | os.O_DIRECTORY)
    try: os.fsync(fd)
    finally: os.close(fd)

class FleetAdapter:
    def __init__(self, runtime, cluster, state_path=None):
        self.s=runtime; self.core=cluster
        self.path=Path(state_path or (runtime.REG.root/'dashboard-cluster-control.json'))
        self.data=self._load()
        self.operation_deadline=None
    def _phase_budget(self, limit):
        if self.operation_deadline is None: return limit
        remaining=self.operation_deadline-time.monotonic()
        if remaining<=0: raise ClusterError('start_deadline_exceeded')
        return min(limit,remaining)
    def _load(self):
        try:
            with self.path.open('rb') as f: raw=f.read(1048577)
            if len(raw)>1048576: raise ClusterError('invalid_control_state')
            data=json.loads(raw)
            if not isinstance(data,dict) or data.get('version')!=1: raise ClusterError('invalid_control_state')
            return data
        except FileNotFoundError: return {'version':1,'state':'unconfigured','actor':None,'ids':[],'plan':None,'error':None}
    def _save(self):
        self.path.parent.mkdir(parents=True,exist_ok=True)
        fd,tmp=tempfile.mkstemp(prefix='.cluster-control-',dir=self.path.parent)
        try:
            with os.fdopen(fd,'w',encoding='utf8') as f:
                if hasattr(os,'fchmod'): os.fchmod(f.fileno(),0o600)
                json.dump(self.data,f,separators=(',',':')); f.flush(); os.fsync(f.fileno())
            os.replace(tmp,self.path)
            sync_directory(self.path.parent)
        finally:
            if os.path.exists(tmp): os.unlink(tmp)
    def save_state(self,state,plan,error):
        if state=='active': self._phase_budget(3)
        self.data.update(state=state,plan=copy.deepcopy(plan),error=error); self._save()
        if state=='active': self._phase_budget(3)
    def _entries(self,ids):
        registry=self.s.REG.read(); entries=[]
        for name in ids:
            transport=registry.get(name)
            if not isinstance(transport,str): raise ClusterError('unregistered_device')
            ident=self.s.REG.device_identity(name); host,port=transport.rsplit(':',1)
            import ipaddress
            ip=ipaddress.ip_address(host)
            if ip.version!=4 or not self.s.private_ip(ip) or not port.isdecimal() or not 1<=int(port)<=65535: raise ClusterError('invalid_transport')
            entries.append((ident['serial'],name,transport,ident))
        entries.sort()
        if len(set(x[0] for x in entries))!=len(entries): raise ClusterError('duplicate_identity')
        return entries
    def _current_claims(self,require=True):
        actor=self.data.get('actor'); ids=self.data.get('ids')
        if not isinstance(actor,str) or not actor.startswith(ACTOR_PREFIX) or not isinstance(ids,list): raise ClusterError('no_owned_claims')
        entries=self._entries(ids); bindings=self.data.get('bindings'); owned=[]
        if not isinstance(bindings,dict): raise ClusterError('missing_bindings')
        for serial,name,transport,ident in entries:
            binding=bindings.get(name)
            if not isinstance(binding,dict) or {k:binding.get(k) for k in ('serial','model','transport')}!={'serial':serial,'model':ident.get('model'),'transport':transport}: raise ClusterError('binding_changed')
            try: self.s.parse_device_ports(json.dumps(binding['ports']))
            except (KeyError,ValueError,TypeError): raise ClusterError('binding_changed')
            lease=self.s.REG.lease(serial)
            if not lease or lease.get('actor')!=actor or lease.get('uncertain') is not True:
                if require: raise ClusterError('claim_mismatch')
                continue
            expected=(self.data.get('lease_hashes') or {}).get(name)
            token=lease.get('token')
            if not isinstance(token,str) or not token: raise ClusterError('claim_mismatch')
            actual=hashlib.sha256(token.encode()).hexdigest()
            if not isinstance(expected,str) or not hmac.compare_digest(expected,actual):
                # A crash can occur after an atomic claim but before recording its digest.
                # Only pre-mutation claiming recovery may resolve this unique actor.
                if require or self.data.get('state')!='claiming' or expected is not None: raise ClusterError('claim_mismatch')
            owned.append((serial,name,transport,ident,lease['token']))
        return owned
    def claim_all(self,ids):
        self._phase_budget(3)
        if self.data.get('state') not in ('unconfigured','stopped','failed') or self.data.get('actor') is not None or self.data.get('ids'): raise ClusterError('controller_busy')
        if not ids or len(ids)>64 or len(set(ids))!=len(ids): raise ClusterError('invalid_devices')
        entries=self._entries(ids); actor=ACTOR_PREFIX+secrets.token_hex(12)
        created=[]
        with contextlib.ExitStack() as stack:
            for serial,_,_,_ in entries: stack.enter_context(self.s.REG.device_lock(serial,timeout=self._phase_budget(3)))
            try:
                current=self.s.REG.read()
                bindings={}
                for serial,name,transport,ident in entries:
                    self._phase_budget(3)
                    if current.get(name)!=transport or self.s.REG.device_identity(name)!=ident or self.s.REG.lease(serial): raise ClusterError('device_busy_or_changed')
                    if self.s.physical_identity(self.s.Adb(timeout=3),transport)!=ident: raise ClusterError('identity_changed')
                    ports=self.s.read_device_ports(transport)
                    bindings[name]={'serial':serial,'model':ident.get('model'),'transport':transport,'ports':ports}
                self.data={'version':1,'state':'claiming','actor':actor,'instance_id':secrets.token_urlsafe(24),'ids':list(ids),'bindings':bindings,'lease_hashes':{},'plan':None,'error':None,'owner_pid':os.getpid()}; self._save()
                for serial,name,transport,ident in entries:
                    self._phase_budget(3)
                    l=self.s.REG.claim(serial,actor,86400,uncertain_reason='cluster_runtime_ownership')
                    created.append((serial,l['token']))
                    self.data['lease_hashes'][name]=hashlib.sha256(l['token'].encode()).hexdigest(); self._save()
                # Persist the pinned lease directory before any model mutation can begin.
                sync_directory(self.s.REG.lease_path(entries[0][0]).parent)
            except Exception:
                for serial,token in reversed(created): self.s.REG.release(serial,actor,token)
                remaining=[self.s.REG.lease(serial) for serial,_,_,_ in entries]
                if any(x and x.get('actor')==actor for x in remaining):
                    self.data.update(state='claiming',error='claim_failed')
                else:
                    self.data.update(state='failed',actor=None,ids=[],error='claim_failed')
                self._save(); raise
        self.data['state']='claimed'; self._save()
    def verify(self,plan):
        claims=self._current_claims(); entries={n:(serial,t,i,token) for serial,n,t,i,token in claims}
        assignments=plan['assignments']; ids={a['device_id'] for a in assignments}
        if ids!=set(entries): raise ClusterError('claim_plan_mismatch')
        if plan.get('_bindings')!=self.data.get('bindings'): raise ClusterError('plan_binding_changed')
        model=plan['model']; head=plan['coordinator_device_id']
        expected_rpc=','.join(entries[a['device_id']][1].rsplit(':',1)[0]+':'+str(self.data['bindings'][a['device_id']]['ports']['rpc']) for a in assignments if a['device_id']!=head)
        if plan.get('rpc')!=expected_rpc: raise ClusterError('plan_binding_changed')
        if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,127}\.gguf',model['id']): raise ClusterError('invalid_model')
        for a in assignments:
            self._phase_budget(3)
            name=a['device_id']; serial,transport,ident,token=entries[name]
            with self.s.REG.device_lock(serial,timeout=3):
                self.s.REG.require_lease(serial,self.data['actor'],token)
                if self.s.REG.read().get(name)!=transport or self.s.REG.device_identity(name)!=ident or self.s.physical_identity(self.s.Adb(timeout=3),transport)!=ident: raise ClusterError('identity_changed')
                if self.s.read_device_ports(transport)!=self.data['bindings'][name]['ports']: raise ClusterError('ports_changed')
                if transport.rsplit(':',1)[0] not in self.s.device_addresses(transport): raise ClusterError('address_changed')
                host=transport.rsplit(':',1)[0]; ports=self.data['bindings'][name]['ports']; status=self.s.getjson(f'http://{host}:{ports["status"]}/status')
                temp=self.s.thermal(self.s.adb_run(transport,'dumpsys','thermalservice'))
                if not self.s.worker_thermal_allowed(transport,status,temp,allow_legacy_worker=name!=head) or status.get('worker') is not True: raise ClusterError('worker_unavailable')
                if type(status.get('workerClients')) is not int or status['workerClients']!=0: raise ClusterError('worker_in_use')
                if name==head and (status.get('coordinator') is not False or status.get('apiReady') is not False): raise ClusterError('unowned_coordinator_running')
                raw=self.s.adb_run(transport,'cat','/proc/meminfo')
                m=re.search(r'(?m)^MemAvailable:\s+(\d+)\s+kB',raw)
                if not m: raise ClusterError('memory_unknown')
                available=int(m.group(1))*1024
                if self.core.node_budget_bytes(available,name==head)<a['estimated_bytes']: raise ClusterError('memory_changed')
                if name==head:
                    path='/storage/emulated/0/Android/data/com.distai.app/files/models/'+model['id']
                    try:
                        output=self.s.adb_run(transport,'run-as','com.distai.app','sha256sum',path,timeout=self._phase_budget(self._hash_budget(model['size_bytes'])))
                        digest=output.split()[0] if output.split() else ''
                        if digest!=model['sha256']: raise ClusterError('model_hash_mismatch')
                    except subprocess.CalledProcessError as exc:
                        error=exc.stderr.decode('utf8','replace').strip() if isinstance(exc.stderr,bytes) else (exc.stderr or '').strip()
                        if error!=f'sha256sum: {path}: Permission denied': raise ClusterError('model_unreadable') from exc
                        self._verify_model_http(host,ports,model)
                    self.s.REG.require_lease(serial,self.data['actor'],token)
                    if self.s.REG.read().get(name)!=transport or self.s.REG.device_identity(name)!=ident or self.s.physical_identity(self.s.Adb(timeout=3),transport)!=ident or self.s.read_device_ports(transport)!=ports: raise ClusterError('identity_or_ports_changed')
        return True
    @staticmethod
    def _hash_budget(size):
        if type(size) is not int or not 1<=size<=128*1024**3: raise ClusterError('invalid_model')
        return min(600,max(30,60+(size//(8*1024*1024))))
    @staticmethod
    def _load_budget(size):
        if type(size) is not int or not 1<=size<=128*1024**3: raise ClusterError('invalid_model')
        return min(900,max(90,(size//(1024*1024))//5))
    def _verify_model_http(self,host,ports,model):
        name=model.get('id'); size=model.get('size_bytes'); expected=model.get('sha256')
        if not isinstance(name,str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,127}\.gguf',name): raise ClusterError('invalid_model')
        if type(size) is not int or not 1<=size<=128*1024**3 or not isinstance(expected,str) or not re.fullmatch(r'[0-9a-f]{64}',expected): raise ClusterError('invalid_model')
        deadline=time.monotonic()+self._phase_budget(self._hash_budget(size))
        digest=hashlib.sha256(); count=0
        with self.s.phone_open(f'http://{host}:{ports["status"]}/files/{name}',timeout=10,deadline=deadline) as response:
            if response.status!=200 or response.headers.get('Content-Length')!=str(size): raise ClusterError('model_size_mismatch')
            while True:
                if time.monotonic()>deadline: raise ClusterError('model_verification_timeout')
                chunk=response.read(min(1024*1024,size-count+1))
                if not chunk: break
                count+=len(chunk)
                if count>size: raise ClusterError('model_size_mismatch')
                digest.update(chunk)
        if count!=size or digest.hexdigest()!=expected: raise ClusterError('model_hash_mismatch')
    def load_active_plan(self):
        if self.data.get('state') not in ('active','stopping','stopped','uncertain'): return None
        plan=self.data.get('plan')
        if not isinstance(plan,dict): raise ClusterError('missing_plan')
        self._current_claims(); return plan
    def _head(self,plan):
        head=plan['coordinator_device_id']
        matches=[e for e in self._current_claims() if e[1]==head]
        if len(matches)!=1: raise ClusterError('coordinator_claim_missing')
        return matches[0]
    def _post(self,host,port,path,payload):
        remaining=self._phase_budget(5)
        body=json.dumps(payload,separators=(',',':')).encode()
        req=urllib.request.Request(f'http://{host}:{port}'+path,data=body,headers={'Content-Type':'application/json'})
        with self.s.phone_open(req,timeout=remaining,deadline=(time.monotonic()+remaining) if self.operation_deadline is not None else None) as r:
            if r.status not in (200,202): raise ClusterError('control_rejected')
            r.read(4096)
    def _verify_owned_identities(self):
        claims=self._current_claims(); registry=self.s.REG.read()
        with contextlib.ExitStack() as stack:
            for serial,_,_,_,_ in claims: stack.enter_context(self.s.REG.device_lock(serial,timeout=3))
            for serial,name,transport,identity,token in claims:
                self.s.REG.require_lease(serial,self.data['actor'],token)
                if registry.get(name)!=transport or self.s.REG.device_identity(name)!=identity or self.s.physical_identity(self.s.Adb(timeout=3),transport)!=identity: raise ClusterError('identity_changed')
                if self.s.read_device_ports(transport)!=self.data['bindings'][name]['ports']: raise ClusterError('ports_changed')
        return claims
    def _runtime_identity(self,transport,modelpath):
        listing=self.s.adb_run(transport,'run-as','com.distai.app','ps','-A','-o','PID,NAME')
        pids=[int(x) for x in re.findall(r'(?m)^\s*(\d+)\s+libllamaserver_[A-Za-z0-9_]+\.so\s*$',listing)]
        if len(pids)!=1: raise ClusterError('runtime_identity_unknown')
        pid=pids[0]
        def stat_ticks():
            raw=self.s.adb_run(transport,'run-as','com.distai.app','cat',f'/proc/{pid}/stat')
            if ')' not in raw: raise ClusterError('runtime_identity_unknown')
            fields=raw.rsplit(')',1)[1].strip().split()
            if len(fields)<=19 or not fields[19].isdigit(): raise ClusterError('runtime_identity_unknown')
            return int(fields[19])
        ticks=stat_ticks()
        raw=self.s.adb_run(transport,'run-as','com.distai.app','cat',f'/proc/{pid}/cmdline')
        boot=self.s.adb_run(transport,'cat','/proc/sys/kernel/random/boot_id').strip()
        if not re.fullmatch(r'[0-9a-fA-F-]{36}',boot): raise ClusterError('runtime_identity_unknown')
        if raw.split('\0')!=self.s.coordinator_command(transport,modelpath) or stat_ticks()!=ticks: raise ClusterError('runtime_identity_changed')
        return {'pid':pid,'start_ticks':ticks,'boot_id':boot.lower(),'cmd_sha256':hashlib.sha256(raw.encode('utf8')).hexdigest()}
    def _require_runtime_identity(self,transport,modelpath):
        saved=self.data.get('runtime_identity')
        if not isinstance(saved,dict) or self._runtime_identity(transport,modelpath)!=saved: raise ClusterError('runtime_identity_changed')
    def _verify_plan_argv(self,cmd,plan):
        def exact(flag,value):
            if cmd.count(flag)!=1: raise ClusterError('runtime_plan_changed')
            i=cmd.index(flag)
            if i+1>=len(cmd) or cmd[i+1]!=str(value): raise ClusterError('runtime_plan_changed')
        exact('-c',plan['context_tokens'])
        if plan['rpc']:
            exact('--rpc',plan['rpc']); exact('-ngl',plan['ngl']+1); exact('-ts',plan['ts'])
            exact('-ot','^(output|output_norm|token_embd)[.]weight$=CPU')
        elif any(flag in cmd for flag in ('--rpc','-ngl','-ts')) or plan['ngl']!=0 or plan['ts']:
            raise ClusterError('runtime_plan_changed')
        tuning=plan.get('coordinator_tuning')
        if tuning is not None:
            if not isinstance(tuning,dict) or not tuning or set(tuning)-{'cpu_threads','batch_threads','poll'}:
                raise ClusterError('runtime_plan_changed')
            for key,flag in (('cpu_threads','-t'),('batch_threads','-tb'),('poll','--poll')):
                if key in tuning: exact(flag,tuning[key])
    def validate_coordinator_tuning(self,plan,tuning):
        """Validate an optional app capability before claims or /coord/start."""
        if not isinstance(tuning,dict) or not tuning or set(tuning)-{'cpu_threads','batch_threads','poll'}:
            raise ClusterError('invalid_coordinator_tuning')
        if any(type(value) is not int for value in tuning.values()): raise ClusterError('invalid_coordinator_tuning')
        head=plan.get('coordinator_device_id'); bindings=plan.get('_bindings')
        if not isinstance(head,str) or not isinstance(bindings,dict) or not isinstance(bindings.get(head),dict): raise ClusterError('plan_binding_changed')
        entries=self._entries([head])
        serial,name,transport,identity=entries[0]; binding=bindings[head]
        if {k:binding.get(k) for k in ('serial','model','transport')}!={'serial':serial,'model':identity.get('model'),'transport':transport}: raise ClusterError('plan_binding_changed')
        if self.s.physical_identity(self.s.Adb(timeout=3),transport)!=identity or self.s.read_device_ports(transport)!=binding.get('ports'): raise ClusterError('plan_binding_changed')
        host=transport.rsplit(':',1)[0]; status=self.s.getjson(f'http://{host}:{binding["ports"]["status"]}/status')
        capability=status.get('coordinator_cpu_tuning') if isinstance(status,dict) else None
        if not isinstance(capability,dict) or capability.get('supported') is not True or set(capability)!={'supported','max_threads','default_cpu_threads','default_batch_threads','default_poll'}: raise ClusterError('coordinator_tuning_unsupported')
        maximum=capability.get('max_threads'); defaults=(capability.get('default_cpu_threads'),capability.get('default_batch_threads'))
        if type(maximum) is not int or not 1<=maximum<=64 or any(type(value) is not int or not 1<=value<=maximum for value in defaults) or type(capability.get('default_poll')) is not int or not 0<=capability['default_poll']<=100: raise ClusterError('coordinator_tuning_unsupported')
        if any(not 1<=tuning[key]<=maximum for key in ('cpu_threads','batch_threads') if key in tuning) or ('poll' in tuning and not 0<=tuning['poll']<=100): raise ClusterError('invalid_coordinator_tuning')
        return {key:tuning[key] for key in ('cpu_threads','batch_threads','poll') if key in tuning}
    def coordinator_tuning_capability(self,name):
        """Read a selected coordinator's bounded capability without making a claim."""
        if not isinstance(name,str): raise ClusterError('invalid_coordinator')
        serial,actual,transport,identity=self._entries([name])[0]
        if actual!=name or self.s.physical_identity(self.s.Adb(timeout=3),transport)!=identity: raise ClusterError('identity_changed')
        ports=self.s.read_device_ports(transport); host=transport.rsplit(':',1)[0]
        status=self.s.getjson(f'http://{host}:{ports["status"]}/status')
        capability=status.get('coordinator_cpu_tuning') if isinstance(status,dict) else None
        if capability=={'supported':False}: return capability
        if not isinstance(capability,dict) or capability.get('supported') is not True or set(capability)!={'supported','max_threads','default_cpu_threads','default_batch_threads','default_poll'}: return {'supported':False}
        maximum=capability.get('max_threads'); defaults=(capability.get('default_cpu_threads'),capability.get('default_batch_threads'))
        if type(maximum) is not int or not 1<=maximum<=64 or any(type(value) is not int or not 1<=value<=maximum for value in defaults) or type(capability.get('default_poll')) is not int or not 0<=capability['default_poll']<=100: return {'supported':False}
        return {key:capability[key] for key in ('supported','max_threads','default_cpu_threads','default_batch_threads','default_poll')}
    def _confirmed_stopped(self,plan,status):
        if status.get('coordinator') is not False or status.get('apiReady') is not False: return False
        entries=self._entries(self.data.get('ids',[])); bindings=self.data.get('bindings',{})
        for serial,name,transport,ident in entries:
            binding=bindings.get(name)
            if not isinstance(binding,dict) or {k:binding.get(k) for k in ('serial','model','transport')}!={'serial':serial,'model':ident.get('model'),'transport':transport}: raise ClusterError('binding_changed')
        head=next((x for x in entries if x[1]==plan['coordinator_device_id']),None)
        if head is None: raise ClusterError('coordinator_missing')
        transport=head[2]
        listing=self.s.adb_run(transport,'run-as','com.distai.app','ps','-A','-o','PID,NAME')
        if re.search(r'(?m)^\s*\d+\s+libllamaserver_[A-Za-z0-9_]+\.so\s*$',listing): return False
        for serial,name,other,ident in entries:
            if name==plan['coordinator_device_id']: continue
            port=bindings[name]['ports']['status']; value=self.s.getjson(f'http://{other.rsplit(":",1)[0]}:{port}/status').get('workerClients')
            if type(value) is not int or value!=0: return False
        return True
    def stop_and_confirm(self,plan):
        self._phase_budget(3)
        self._verify_owned_identities()
        _,_,transport,_,_=self._head(plan); host=transport.rsplit(':',1)[0]
        ports=self.data['bindings'][plan['coordinator_device_id']]['ports']; status=self.s.getjson(f'http://{host}:{ports["status"]}/status')
        if status.get('coordinator') is False and status.get('apiReady') is False:
            if self._confirmed_stopped(plan,status): return
            raise ClusterError('stop_unconfirmed')
        if self.data.get('state') not in ('active','stopping','uncertain'): raise ClusterError('unowned_coordinator_running')
        # Ownership requires the real process to match the saved plan before any stop.
        cmd=self.s.coordinator_command(transport,'/storage/emulated/0/Android/data/com.distai.app/files/models/'+plan['model']['id'])
        if self.s.rpc_addresses(cmd)!=[x for x in plan['rpc'].split(',') if x]: raise ClusterError('runtime_membership_changed')
        self._verify_plan_argv(cmd,plan)
        self._require_runtime_identity(transport,'/storage/emulated/0/Android/data/com.distai.app/files/models/'+plan['model']['id'])
        if not self.s.idle_confirmed(host,ports['api']): raise ClusterError('generation_busy')
        self._post(host,ports['status'],'/coord/stop',{})
        deadline=time.monotonic()+30
        while time.monotonic()<deadline:
            try:
                status=self.s.getjson(f'http://{host}:{ports["status"]}/status')
                if self._confirmed_stopped(plan,status): return
            except ClusterError:
                raise
            except (OSError,ValueError,urllib.error.URLError):
                pass
            time.sleep(1)
        raise ClusterError('stop_unconfirmed')
    def start_and_confirm(self,plan):
        self._phase_budget(3)
        _,_,transport,_,_=self._head(plan); host=transport.rsplit(':',1)[0]
        ports=self.data['bindings'][plan['coordinator_device_id']]['ports']
        load_budget=self._load_budget(plan['model']['size_bytes'])
        payload={'model':plan['model']['id'],'source':'','ngl':plan['ngl'],'ctx':plan['context_tokens']}
        if plan['rpc']: payload.update(rpc=plan['rpc'],ts=plan['ts'])
        if 'coordinator_tuning' in plan: payload.update(plan['coordinator_tuning'])
        self._post(host,ports['status'],'/coord/start',payload)
        deadline=time.monotonic()+self._phase_budget(load_budget); prior={}
        while time.monotonic()<deadline:
            self._phase_budget(3)
            try:
                status=self.s.getjson(f'http://{host}:{ports["status"]}/status')
                if status.get('coordinator') is True and status.get('apiReady') is True:
                    props=self.s.getjson(f'http://{host}:{ports["api"]}/props')
                    modelpath='/storage/emulated/0/Android/data/com.distai.app/files/models/'+plan['model']['id']
                    if props.get('model_alias')==modelpath and props.get('is_sleeping') is False:
                        cmd=self.s.coordinator_command(transport,modelpath)
                        if self.s.rpc_addresses(cmd)!=[x for x in plan['rpc'].split(',') if x]: raise ClusterError('runtime_membership_changed')
                        self._verify_plan_argv(cmd,plan)
                        if self.data.get('runtime_identity') is None:
                            self.data['runtime_identity']=self._runtime_identity(transport,modelpath)
                            self.data['runtime_identity_state']='coordinator_observed_pending_workers'
                            self._phase_budget(3)
                            self._save()
                        complete=True
                        for serial,name,other,ident,token in self._current_claims():
                            self._phase_budget(3)
                            if name==plan['coordinator_device_id']: continue
                            wp=self.data['bindings'][name]['ports']; w=self.s.getjson(f'http://{other.rsplit(":",1)[0]}:{wp["status"]}/status')
                            evidence=self.s.worker_evidence(w,prior.get(name),self.s.now()); prior[name]=evidence
                            if not evidence or not evidence['confirmed']: complete=False
                        if complete:
                            self._require_runtime_identity(transport,modelpath)
                            self.data['runtime_identity_state']='worker_proof_confirmed'
                            self._phase_budget(3)
                            self._save()
                            return
            except ClusterError:
                raise
            except (OSError,ValueError,urllib.error.URLError):
                prior={}
            time.sleep(self._phase_budget(2))
        raise ClusterError('start_unconfirmed')
    def recover_unstarted_claims(self):
        if self.data.get('state')=='stopped':
            self.recover_stopped()
            return {'state':'stopped'}
        # Claim/verification can fail before any native start dispatch.  The
        # claim path already proves this exact empty tuple has no owned lease;
        # acknowledging it must therefore not inspect or touch a phone.
        if self.data.get('state')=='failed' and self.data.get('actor') is None and self.data.get('ids')==[] and self.data.get('plan') is None:
            self.data.update(state='stopped',error=None); self._save()
            return {'state':'stopped'}
        if self.data.get('state') not in ('claiming','claimed'): raise ClusterError('recovery_requires_manual_resolution')
        # These phases are persisted before any stop/start dispatch.
        self.release_all()
        return {'state':self.data['state']}
    def recover_stopped(self):
        if self.data.get('state')!='stopped': return False
        if self.data.get('actor') is None and not self.data.get('ids'): return True
        plan=self.data.get('plan'); actor=self.data.get('actor'); bindings=self.data.get('bindings')
        if not isinstance(plan,dict) or not isinstance(actor,str) or not isinstance(bindings,dict): raise ClusterError('recovery_unavailable')
        entries=self._entries(self.data.get('ids',[])); leases=[]
        with contextlib.ExitStack() as stack:
            for serial,_,_,_ in entries: stack.enter_context(self.s.REG.device_lock(serial,timeout=3))
            for serial,name,transport,ident in entries:
                binding=bindings.get(name)
                if not isinstance(binding,dict) or {k:binding.get(k) for k in ('serial','model','transport')}!={'serial':serial,'model':ident.get('model'),'transport':transport}: raise ClusterError('binding_changed')
                if self.s.physical_identity(self.s.Adb(timeout=3),transport)!=ident: raise ClusterError('identity_changed')
                if self.s.read_device_ports(transport)!=binding.get('ports'): raise ClusterError('ports_changed')
                lease=self.s.REG.lease(serial)
                if lease:
                    if lease.get('actor')!=actor or lease.get('uncertain') is not True: raise ClusterError('device_busy')
                    expected=(self.data.get('lease_hashes') or {}).get(name); token=lease.get('token')
                    if not isinstance(expected,str) or not isinstance(token,str) or not hmac.compare_digest(expected,hashlib.sha256(token.encode()).hexdigest()): raise ClusterError('claim_mismatch')
                    leases.append((serial,lease['token']))
            head=next((x for x in entries if x[1]==plan['coordinator_device_id']),None)
            if head is None: raise ClusterError('coordinator_missing')
            hp=bindings[head[1]]['ports']; status=self.s.getjson(f'http://{head[2].rsplit(":",1)[0]}:{hp["status"]}/status')
            if not self._confirmed_stopped(plan,status): raise ClusterError('stop_unconfirmed')
            for serial,token in leases: self.s.REG.release(serial,actor,token)
            self.data.update(actor=None,ids=[]); self._save()
        return True
    def borrow_chat(self,name):
        if self.data.get('state')!='active': raise ClusterError('not_managed')
        plan=self.load_active_plan()
        if plan['coordinator_device_id']!=name: raise ClusterError('not_coordinator')
        claims=self._current_claims(); head=next((x for x in claims if x[1]==name),None)
        if head is None: raise ClusterError('claim_mismatch')
        _,_,transport,ident,_=head; host=transport.rsplit(':',1)[0]
        registry=self.s.REG.read(); worker_proofs=[]
        for serial,device,other,identity,token in claims:
            with self.s.REG.device_lock(serial,timeout=3):
                self.s.REG.require_lease(serial,self.data['actor'],token)
                if registry.get(device)!=other or self.s.REG.device_identity(device)!=identity or self.s.physical_identity(self.s.Adb(timeout=3),other)!=identity: raise ClusterError('identity_changed')
                ports=self.s.read_device_ports(other)
                if ports!=self.data['bindings'][device]['ports']: raise ClusterError('ports_changed')
                try: status=self.s.getjson(f'http://{other.rsplit(":",1)[0]}:{ports["status"]}/status')
                except (TimeoutError,socket.timeout,urllib.error.URLError) as exc: raise endpoint_phase_error('preflight_status',exc) from None
                thermal=self.s.thermal(self.s.adb_run(other,'dumpsys','thermalservice'))
                # Its own code for the heat check: it clears by itself within seconds and the chat route waits for it.
                if not self.s.worker_thermal_allowed(other,status,thermal,allow_legacy_worker=device!=name): raise ClusterError('thermal_hold')
                if status.get('worker') is not True: raise ClusterError('worker_unavailable')
                if device!=name and (type(status.get('workerClients')) is not int or status['workerClients']!=1): raise ClusterError('worker_unavailable')
                if device!=name: worker_proofs.append(worker_request_proof(device,status))
        ports=self.data['bindings'][name]['ports']
        try: props=self.s.getjson(f'http://{host}:{ports["api"]}/props')
        except (TimeoutError,socket.timeout,urllib.error.URLError) as exc: raise endpoint_phase_error('preflight_props',exc) from None
        modelpath='/storage/emulated/0/Android/data/com.distai.app/files/models/'+plan['model']['id']
        if props.get('model_alias')!=modelpath or props.get('is_sleeping') is not False: raise ClusterError('model_changed')
        cmd=self.s.coordinator_command(transport,modelpath); endpoints=self.s.rpc_addresses(cmd)
        if endpoints!=[x for x in plan['rpc'].split(',') if x]: raise ClusterError('runtime_membership_changed')
        self._verify_plan_argv(cmd,plan)
        self._require_runtime_identity(transport,modelpath)
        if not self.s.idle_confirmed(host,ports['api']): raise ClusterError('generation_busy')
        return {'transport':transport,'identity':ident,'ports':ports,'model':modelpath,'topology_hash':self.s.topology_digest(endpoints),'generation_hash':self.s.runtime_identity_hash(self.data['runtime_identity']),'worker_proofs':worker_proofs},[x[0] for x in claims]

    def confirm_borrowed_workers(self,name,expected):
        plan=self.load_active_plan(); claims=self._current_claims(); result=[]
        for serial,device,transport,identity,token in claims:
            if device==name: continue
            with self.s.REG.device_lock(serial,timeout=3):
                self.s.REG.require_lease(serial,self.data['actor'],token)
                if self.s.REG.read().get(device)!=transport or self.s.REG.device_identity(device)!=identity or self.s.physical_identity(self.s.Adb(timeout=3),transport)!=identity: raise ClusterError('postcheck_identity_changed')
                ports=self.s.read_device_ports(transport)
                if ports!=self.data['bindings'][device]['ports']: raise ClusterError('postcheck_ports_changed')
                try: status=self.s.getjson(f'http://{transport.rsplit(":",1)[0]}:{ports["status"]}/status')
                except (TimeoutError,socket.timeout,urllib.error.URLError) as exc: raise endpoint_phase_error('postcheck',exc) from None
                proof=worker_request_proof(device,status); prior=next((x for x in expected if x['device_id']==device),None)
                if prior is None or proof['worker_run_id']!=prior['worker_run_id']: raise ClusterError('worker_participation_changed')
                if proof.get('kind')=='rpc_graph_success':
                    if prior.get('kind')!='rpc_graph_success' or proof['graph_success_count_before']<=prior['graph_success_count_before']: raise ClusterError('worker_graph_not_advanced')
                    proof['graph_success_count_after']=proof.pop('graph_success_count_before')
                    proof['graph_success_count_before']=prior['graph_success_count_before']
                elif proof.get('kind')!=prior.get('kind') or proof.get('observed_blocks')!=prior.get('observed_blocks'):
                    raise ClusterError('worker_participation_changed')
                result.append(proof)
        if {x['device_id'] for x in result}!={x['device_id'] for x in expected}: raise ClusterError('worker_participation_missing')
        return result
    def release_all(self):
        if self.data.get('actor') is None and not self.data.get('ids'): return
        actor=self.data.get('actor'); owned=self._current_claims(require=False)
        entries=self._entries(self.data.get('ids',[]))
        with contextlib.ExitStack() as stack:
            for serial,_,_,_ in entries: stack.enter_context(self.s.REG.device_lock(serial,timeout=3))
            for serial,name,transport,identity,token in owned:
                self.s.REG.require_lease(serial,actor,token)
                if self.s.physical_identity(self.s.Adb(timeout=3),transport)!=identity or self.s.read_device_ports(transport)!=self.data['bindings'][name]['ports']: raise ClusterError('binding_changed')
            for serial,name,transport,ident,token in owned: self.s.REG.release(serial,actor,token)
        self.data.update(actor=None,ids=[],state='failed' if self.data.get('state') in ('claiming','claimed') else self.data.get('state')); self._save()




