import contextlib, importlib.util, tempfile, types, unittest
from pathlib import Path
spec=importlib.util.spec_from_file_location('adapter',Path(__file__).with_name('cluster_adapter.py'))
a=importlib.util.module_from_spec(spec); spec.loader.exec_module(a)
class FakeRegistry:
    def __init__(self): self.leases={}; self.fail_on=None; self.released=[]; self.mapping={'a':'192.168.1.1:1234','b':'192.168.1.2:2345'}
    def read(self): return dict(self.mapping)
    def device_identity(self,n): return {'serial':n,'model':n}
    def device_lock(self,*args,**kwargs): return contextlib.nullcontext()
    def lease_path(self,serial): return self.root/'leases'/serial
    def lease(self,serial): return self.leases.get(serial)
    def require_lease(self,serial,actor,token):
        value=self.leases.get(serial)
        if not value or value['actor']!=actor or value['token']!=token: raise ValueError('mismatch')
    def claim(self,serial,actor,ttl,uncertain_reason=None):
        if serial==self.fail_on: raise ValueError('claim failure')
        self.leases[serial]={'actor':actor,'uncertain':True,'reason':uncertain_reason,'token':'token-'+serial}
        return self.leases[serial]
    def release(self,serial,actor,token):
        lease=self.leases[serial]
        if lease['actor']!=actor or lease['token']!=token: raise ValueError('mismatch')
        self.released.append(serial); del self.leases[serial]
class AdapterTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.reg=FakeRegistry(); self.reg.root=Path(self.tmp.name); (self.reg.root/'leases').mkdir()
        self.runtime=types.SimpleNamespace(REG=self.reg,runtime_identity_hash=lambda value:'generationhash',topology_digest=lambda endpoints:'topologyhash',shutdown_socket=lambda sock:None,private_ip=lambda ip:ip.is_private,Adb=lambda **k:None,physical_identity=lambda adb,t:{'serial':'a' if t.endswith('1234') else 'b','model':'a' if t.endswith('1234') else 'b'},read_device_ports=lambda t:{'rpc':50052,'status':50053,'api':8080,'bench':50059},parse_device_ports=lambda text:__import__('json').loads(text),worker_thermal_allowed=lambda transport,status,thermal,allow_legacy_worker: thermal is not None and thermal<3)
        self.core=types.SimpleNamespace(RESERVE=100,node_budget_bytes=lambda available,coordinator: int(available*(.6 if coordinator else .5))-100)
        self.path=Path(self.tmp.name)/'state.json'
        self.adapter=a.FleetAdapter(self.runtime,self.core,self.path)
    def test_partial_claim_failure_releases_only_new_claims(self):
        self.reg.fail_on='b'
        with self.assertRaises(ValueError): self.adapter.claim_all(['a','b'])
        self.assertEqual(self.reg.released,['a']); self.assertEqual(self.reg.leases,{})
    def test_claim_error_after_persist_retains_actor_for_recovery(self):
        original=self.reg.claim
        def uncertain(serial,actor,ttl,uncertain_reason=None):
            value=original(serial,actor,ttl,uncertain_reason)
            if serial=='b': raise OSError('after atomic claim')
            return value
        self.reg.claim=uncertain
        with self.assertRaises(OSError): self.adapter.claim_all(['a','b'])
        self.assertEqual(self.adapter.data['state'],'claiming'); self.assertEqual(set(self.reg.leases),{'b'})
        restored=a.FleetAdapter(self.runtime,self.core,self.path); restored.recover_unstarted_claims()
        self.assertEqual(self.reg.leases,{})
    def test_restart_recovers_claims_without_exposing_or_releasing(self):
        self.adapter.claim_all(['a','b'])
        plan={'coordinator_device_id':'a','assignments':[{'device_id':'a'},{'device_id':'b'}]}
        self.adapter.save_state('active',plan,None)
        restored=a.FleetAdapter(self.runtime,self.core,self.path)
        self.assertEqual(restored.load_active_plan(),plan)
        self.assertEqual(set(x[0] for x in restored._current_claims()),{'a','b'})
        self.assertEqual(self.reg.released,[])
        self.reg.leases['b']['actor']='other'
        with self.assertRaises(a.ClusterError): restored.load_active_plan()
    def test_crash_before_mutation_can_recover_claims(self):
        self.adapter.claim_all(['a','b'])
        restored=a.FleetAdapter(self.runtime,self.core,self.path)
        restored.recover_unstarted_claims()
        self.assertEqual(self.reg.leases,{}); self.assertEqual(restored.data['state'],'failed')
    def test_empty_preverification_failed_state_can_be_acknowledged_without_phone(self):
        self.adapter.data.update(state='failed',actor=None,ids=[],plan=None,error='model_unreadable'); self.adapter._save()
        self.assertEqual(self.adapter.recover_unstarted_claims(),{'state':'stopped'})
        self.assertEqual((self.adapter.data['state'],self.adapter.data['actor'],self.adapter.data['ids'],self.adapter.data['plan']),('stopped',None,[],None))
        self.assertEqual(self.reg.leases,{})
    def test_failed_recovery_rejects_any_plan_actor_or_ids(self):
        for update in ({'plan':{}},{'actor':'owner'},{'ids':['a']},{'state':'uncertain','actor':None,'ids':[],'plan':None}):
            self.adapter.data.update(state='failed',actor=None,ids=[],plan=None); self.adapter.data.update(**update)
            with self.assertRaisesRegex(a.ClusterError,'recovery_requires_manual_resolution'): self.adapter.recover_unstarted_claims()
    def test_stale_plan_binding_or_rpc_fails_before_network(self):
        self.adapter.claim_all(['a','b'])
        assignments=[{'device_id':'a'},{'device_id':'b'}]
        plan={'assignments':assignments,'coordinator_device_id':'a','model':{'id':'x.gguf'},'rpc':'192.168.1.2:50052','_bindings':dict(self.adapter.data['bindings'])}
        plan['_bindings']['a']=dict(plan['_bindings']['a'],transport='192.168.1.9:1234')
        with self.assertRaisesRegex(a.ClusterError,'plan_binding_changed'): self.adapter.verify(plan)
        plan['_bindings']=dict(self.adapter.data['bindings']); plan['rpc']='192.168.1.9:50052'
        with self.assertRaisesRegex(a.ClusterError,'plan_binding_changed'): self.adapter.verify(plan)
        self.reg.mapping['a']='192.168.1.9:1234'
        with self.assertRaisesRegex(a.ClusterError,'binding_changed'): self.adapter._current_claims()
    def test_mixed_ports_and_changed_config_fail_closed(self):
        old={'rpc':62052,'status':62053,'api':8080,'bench':62059}; legacy={'rpc':50052,'status':50053,'api':8080,'bench':50059}
        self.runtime.read_device_ports=lambda t:dict(old if t.endswith('1234') else legacy)
        self.adapter.claim_all(['a','b'])
        self.assertEqual(self.adapter.data['bindings']['a']['ports'],old)
        plan={'assignments':[{'device_id':'a','estimated_bytes':1},{'device_id':'b','estimated_bytes':1}], 'coordinator_device_id':'a','model':{'id':'x.gguf'},'rpc':'192.168.1.2:50052','_bindings':dict(self.adapter.data['bindings'])}
        self.runtime.read_device_ports=lambda t:dict(legacy)
        with self.assertRaisesRegex(a.ClusterError,'ports_changed'): self.adapter.verify(plan)
        self.assertEqual(set(self.reg.leases),{'a','b'})
    def test_fixed_model_http_stream_hash_size_and_boundary(self):
        import io,hashlib
        blob=b'gguf-fixture'; model={'id':'model.gguf','size_bytes':len(blob),'sha256':hashlib.sha256(blob).hexdigest()}
        class Response(io.BytesIO):
            status=200
            def __init__(self,data,declared): super().__init__(data); self.headers={'Content-Length':str(declared)}; self.fp=types.SimpleNamespace(raw=types.SimpleNamespace(_sock=object()))
        requests=[]
        self.runtime.phone_open=lambda url,timeout,deadline: (requests.append((url,timeout)) or Response(blob,len(blob)))
        self.adapter._verify_model_http('192.168.1.1',{'status':62053},model)
        self.assertEqual(requests[0][0],'http://192.168.1.1:62053/files/model.gguf')
        self.runtime.phone_open=lambda *args,**kwargs:Response(blob+b'x',len(blob))
        with self.assertRaisesRegex(a.ClusterError,'model_size_mismatch'): self.adapter._verify_model_http('host',{'status':62053},model)
        self.runtime.phone_open=lambda *args,**kwargs:Response(b'bad',len(blob))
        with self.assertRaisesRegex(a.ClusterError,'model_hash_mismatch'): self.adapter._verify_model_http('host',{'status':62053},model)
        self.runtime.phone_open=lambda *args,**kwargs:Response(blob,999)
        with self.assertRaisesRegex(a.ClusterError,'model_size_mismatch'): self.adapter._verify_model_http('host',{'status':62053},model)
        with self.assertRaisesRegex(a.ClusterError,'invalid_model'): self.adapter._verify_model_http('host',{'status':62053},dict(model,id='../bad.gguf'))
    def test_permission_denied_only_and_identity_rechecked(self):
        import hashlib,subprocess,io
        blob=b'model'; digest=hashlib.sha256(blob).hexdigest()
        self.adapter.claim_all(['a','b'])
        plan={'assignments':[{'device_id':'a','estimated_bytes':1},{'device_id':'b','estimated_bytes':1}], 'coordinator_device_id':'a','model':{'id':'x.gguf','size_bytes':len(blob),'sha256':digest},'rpc':'192.168.1.2:50052','_bindings':dict(self.adapter.data['bindings'])}
        self.runtime.device_addresses=lambda t:[t.rsplit(':',1)[0]]; self.runtime.thermal=lambda x:0
        self.runtime.getjson=lambda url:{'worker':True,'workerClients':0,'coordinator':False,'apiReady':False}
        modelpath='/storage/emulated/0/Android/data/com.distai.app/files/models/x.gguf'
        def adb(transport,*args,**kwargs):
            if 'sha256sum' in args: raise subprocess.CalledProcessError(1,'adb',stderr=('sha256sum: '+modelpath+': Permission denied').encode())
            if '/proc/meminfo' in args: return 'MemAvailable: 100000 kB\n'
            return 'Thermal Status: 0'
        self.runtime.adb_run=adb
        class Response(io.BytesIO):
            status=200
            headers={'Content-Length':str(len(blob))}
            def __init__(self,data): super().__init__(data); self.fp=types.SimpleNamespace(raw=types.SimpleNamespace(_sock=object()))
        self.runtime.phone_open=lambda *args,**kwargs:Response(blob)
        self.assertTrue(self.adapter.verify(plan))
        prior=self.runtime.physical_identity; calls=[0]
        def changed(adb,t):
            if t.endswith('1234'):
                calls[0]+=1
                if calls[0]>1:return {'serial':'other','model':'a'}
            return prior(adb,t)
        self.runtime.physical_identity=changed
        with self.assertRaisesRegex(a.ClusterError,'identity_or_ports_changed'): self.adapter.verify(plan)
        self.runtime.physical_identity=prior
        original_ports=self.runtime.read_device_ports; port_calls=[0]
        def ports_changed(t):
            if t.endswith('1234'):
                port_calls[0]+=1
                if port_calls[0]>1: return dict(original_ports(t),status=62053)
            return original_ports(t)
        self.runtime.read_device_ports=ports_changed
        with self.assertRaisesRegex(a.ClusterError,'identity_or_ports_changed'): self.adapter.verify(plan)
        self.runtime.read_device_ports=original_ports
        def missing(transport,*args,**kwargs):
            if 'sha256sum' in args: raise subprocess.CalledProcessError(1,'adb',stderr=b'sha256sum: missing: No such file or directory')
            return adb(transport,*args)
        self.runtime.adb_run=missing
        self.runtime.phone_open=lambda *a,**k:self.fail('unexpected fallback')
        with self.assertRaisesRegex(a.ClusterError,'model_unreadable'): self.adapter.verify(plan)
        def timeout(transport,*args,**kwargs):
            if 'sha256sum' in args: raise subprocess.TimeoutExpired('adb',kwargs['timeout'])
            return adb(transport,*args)
        self.runtime.adb_run=timeout
        with self.assertRaises(subprocess.TimeoutExpired): self.adapter.verify(plan)
    def test_runtime_identity_reads_boot_pid_start_and_command(self):
        import hashlib
        cmd='/data/libllamaserver_v82.so\0-m\0/model.gguf\0'; fields=['S']+['0']*18+['765432']+['0']*4
        def adb(transport,*args):
            if args[-1]=='ps' or 'ps' in args: return '123 libllamaserver_v82.so\n'
            if args[-1].endswith('/stat'): return '123 (llama) '+' '.join(fields)
            if args[-1].endswith('/cmdline'): return cmd
            if args[-1].endswith('/boot_id'): return '4a70f70e-1e62-424a-a4ba-af7ae676a5c1\n'
            raise AssertionError(args)
        self.runtime.adb_run=adb; self.runtime.coordinator_command=lambda *args:cmd.split('\0')
        identity=self.adapter._runtime_identity('transport','/model.gguf')
        self.assertEqual(identity['pid'],123); self.assertEqual(identity['start_ticks'],765432)
        self.assertEqual(identity['cmd_sha256'],hashlib.sha256(cmd.encode()).hexdigest())
    def test_runtime_identity_change_rejected(self):
        self.adapter.claim_all(['a','b']); self.adapter.data['runtime_identity']={'pid':7,'start_ticks':10,'boot_id':'x','cmd_sha256':'y'}
        self.adapter._runtime_identity=lambda *args: {'pid':7,'start_ticks':11,'boot_id':'x','cmd_sha256':'y'}
        with self.assertRaisesRegex(a.ClusterError,'runtime_identity_changed'): self.adapter._require_runtime_identity('transport','model')
    def test_stopped_with_residual_claims_refuses_new_owner(self):
        self.adapter.claim_all(['a','b'])
        plan={'coordinator_device_id':'a','assignments':[{'device_id':'a'},{'device_id':'b'}]}
        self.adapter.save_state('stopped',plan,None)
        actor=self.adapter.data['actor']; self.reg.release('a',actor,self.reg.leases['a']['token'])
        restarted=a.FleetAdapter(self.runtime,self.core,self.path)
        with self.assertRaisesRegex(a.ClusterError,'controller_busy'): restarted.claim_all(['a'])
        loaded=a.FleetAdapter(self.runtime,self.core,self.path)
        self.assertEqual(loaded.data['actor'],actor); self.assertEqual(loaded.data['ids'],['a','b']); self.assertEqual(set(self.reg.leases),{'b'})
    def test_stopped_recovery_handles_partial_release(self):
        self.adapter.claim_all(['a','b'])
        plan={'coordinator_device_id':'a','assignments':[{'device_id':'a'},{'device_id':'b'}]}
        self.adapter.save_state('stopped',plan,None)
        self.reg.release('a',self.adapter.data['actor'],self.reg.leases['a']['token'])
        self.runtime.Adb=lambda **kw:None
        self.runtime.physical_identity=lambda adb,t: {'serial':'a' if t.endswith('1234') else 'b','model':'a' if t.endswith('1234') else 'b'}
        self.runtime.adb_run=lambda *args:'PID NAME\n'
        self.runtime.getjson=lambda url: {'coordinator':False,'apiReady':False} if '192.168.1.1' in url else {'workerClients':0}
        restored=a.FleetAdapter(self.runtime,self.core,self.path)
        self.assertEqual(restored.recover_unstarted_claims(),{'state':'stopped'})
        self.assertEqual(self.reg.leases,{}); self.assertIsNone(restored.data['actor'])
    def test_managed_chat_borrows_without_releasing(self):
        self.adapter.claim_all(['a','b'])
        plan={'coordinator_device_id':'a','model':{'id':'model.gguf'},'rpc':'192.168.1.2:50052','assignments':[{'device_id':'a'},{'device_id':'b'}]}
        self.adapter.save_state('active',plan,None)
        rt=self.runtime; rt.Adb=lambda **kw:None; rt.physical_identity=lambda adb,t: {'serial':'a' if t.endswith('1234') else 'b','model':'a' if t.endswith('1234') else 'b'}
        rt.thermal=lambda text:0; rt.adb_run=lambda *args:'Thermal Status: 0'; rt.idle_confirmed=lambda host,port:True
        rt.coordinator_command=lambda *args:['command']; rt.rpc_addresses=lambda cmd:['192.168.1.2:50052']; self.adapter._require_runtime_identity=lambda *args:None; self.adapter._verify_plan_argv=lambda *args:None; self.adapter.data['runtime_identity']={'pid':1}
        def get(url):
            if url.endswith('/props'): return {'model_alias':'/storage/emulated/0/Android/data/com.distai.app/files/models/model.gguf','is_sleeping':False}
            return {'worker':True,'workerClients':1,'workerRunId':'0c5ae534-6479-4afa-a093-987a18fe9754','workerObservedBlocks':[15,16]}
        rt.getjson=get
        target,serials=self.adapter.borrow_chat('a')
        self.assertEqual(serials,['a','b']); self.assertEqual(target['transport'],'192.168.1.1:1234')
        self.assertEqual(self.reg.released,[]); self.assertEqual(set(self.reg.leases),{'a','b'})
        # a phone that reports itself too warm refuses with its own code, the claims stay
        rt.worker_thermal_allowed=lambda *args,**kw:False
        with self.assertRaises(a.ClusterError) as refused: self.adapter.borrow_chat('a')
        self.assertEqual(str(refused.exception),'thermal_hold'); self.assertEqual(set(self.reg.leases),{'a','b'})
    def test_start_persists_owned_identity_before_empty_worker_proof(self):
        from unittest.mock import patch
        self.adapter.claim_all(['a','b'])
        plan={'coordinator_device_id':'a','model':{'id':'model.gguf','size_bytes':1},'rpc':'192.168.1.2:50052','ngl':1,'ts':'2','context_tokens':512,'assignments':[{'device_id':'a'},{'device_id':'b'}]}
        self.adapter.save_state('starting',plan,None); self.adapter._post=lambda *args:None
        self.runtime.getjson=lambda url: {'coordinator':True,'apiReady':True} if url.endswith('/status') and '1.1' in url else ({'worker':True,'workerClients':1,'workerRunId':'bad','workerObservedBlocks':[]} if url.endswith('/status') else {'model_alias':'/storage/emulated/0/Android/data/com.distai.app/files/models/model.gguf','is_sleeping':False})
        self.runtime.coordinator_command=lambda *args:['cmd']; self.runtime.rpc_addresses=lambda cmd:['192.168.1.2:50052']; self.runtime.worker_evidence=lambda *args:None; self.runtime.now=lambda:'now'; self.adapter._verify_plan_argv=lambda *args:None; self.adapter._runtime_identity=lambda *args:{'pid':7,'start_ticks':9,'boot_id':'x','cmd_sha256':'y'}
        with patch.object(a.time,'sleep',side_effect=RuntimeError('stop test')):
            with self.assertRaises(RuntimeError): self.adapter.start_and_confirm(plan)
        self.assertEqual(self.adapter.data['runtime_identity_state'],'coordinator_observed_pending_workers')
        self.assertEqual(self.adapter.data['runtime_identity']['pid'],7)
    def test_worker_request_proof_rejects_changed_or_empty_evidence(self):
        good={'worker':True,'workerClients':1,'workerRunId':'0c5ae534-6479-4afa-a093-987a18fe9754','workerObservedBlocks':[1,2]}
        self.assertEqual(a.worker_request_proof('b',good)['observed_blocks'],[1,2])
        for bad in (dict(good,workerRunId='bad'),dict(good,workerObservedBlocks=[]),dict(good,workerClients=2),{'worker':True,'workerClients':1}):
            with self.assertRaises(a.ClusterError): a.worker_request_proof('b',bad)
    def test_graph_proof_version_and_count_are_exact_json_values(self):
        base={'worker':True,'workerClients':1,'workerRunId':'0c5ae534-6479-4afa-a093-987a18fe9754','workerObservedBlocks':[2,1],'workerComputeProofVersion':1,'workerComputeSuccessCount':7}
        proof=a.worker_request_proof('b',base); self.assertEqual((proof['kind'],proof['observed_blocks'],proof['graph_success_count_before']),('rpc_graph_success',[1,2],7))
        for update in ({'workerComputeProofVersion':True},{'workerComputeProofVersion':2},{'workerComputeProofVersion':'1'},{'workerComputeSuccessCount':True},{'workerComputeSuccessCount':1.0},{'workerComputeSuccessCount':-1},{'workerComputeSuccessCount':2**53}):
            with self.assertRaises(a.ClusterError): a.worker_request_proof('b',dict(base,**update))
        legacy=dict(base); legacy['workerComputeProofVersion']=None; legacy['workerComputeSuccessCount']=None
        self.assertEqual(a.worker_request_proof('b',legacy)['kind'],'repack_observed')
    def test_refused_status_endpoint_is_unavailable_not_timeout(self):
        import urllib.error
        self.assertEqual(str(a.endpoint_phase_error('preflight_status',urllib.error.URLError(ConnectionRefusedError()))),'preflight_status_unavailable')
        self.assertEqual(str(a.endpoint_phase_error('preflight_status',urllib.error.URLError(TimeoutError()))),'preflight_status_timeout')
    def test_stop_requires_process_gone_and_worker_idle(self):
        self.adapter.claim_all(['a','b'])
        plan={'coordinator_device_id':'a','assignments':[{'device_id':'a'},{'device_id':'b'}]}
        self.adapter.save_state('active',plan,None)
        self.runtime.adb_run=lambda *args:' 123 libllamaserver_v82.so\n'
        self.runtime.getjson=lambda url:{'workerClients':0}
        self.assertFalse(self.adapter._confirmed_stopped(plan,{'coordinator':False,'apiReady':False}))
        self.runtime.adb_run=lambda *args:'PID NAME\n'
        self.runtime.getjson=lambda url:{'workerClients':1}
        self.assertFalse(self.adapter._confirmed_stopped(plan,{'coordinator':False,'apiReady':False}))
        self.runtime.getjson=lambda url:{'workerClients':0}
        self.assertTrue(self.adapter._confirmed_stopped(plan,{'coordinator':False,'apiReady':False}))
    def test_single_coordinator_start_omits_empty_rpc(self):
        self.adapter.claim_all(['a'])
        plan={'coordinator_device_id':'a','model':{'id':'model.gguf','size_bytes':105000000},'rpc':'','ngl':0,'ts':'','context_tokens':512,'assignments':[{'device_id':'a'}]}
        self.adapter.save_state('starting',plan,None); sent=[]
        self.adapter._post=lambda host,port,path,payload:sent.append(payload)
        self.runtime.getjson=lambda url: {'coordinator':True,'apiReady':True} if url.endswith('/status') else {'model_alias':'/storage/emulated/0/Android/data/com.distai.app/files/models/model.gguf','is_sleeping':False}
        self.runtime.coordinator_command=lambda *a:['cmd']; self.runtime.rpc_addresses=lambda cmd:[]
        self.adapter._runtime_identity=lambda *a:{'pid':1,'start_ticks':1,'boot_id':'x','cmd_sha256':'y'}; self.adapter._verify_plan_argv=lambda *a:None
        self.adapter.start_and_confirm(plan)
        self.assertEqual(len(sent),1); self.assertNotIn('rpc',sent[0]); self.assertNotIn('ts',sent[0]); self.assertEqual(sent[0]['ngl'],0)
        plan['coordinator_tuning']={'cpu_threads':2,'batch_threads':3,'poll':100}; sent.clear()
        self.adapter.start_and_confirm(plan)
        self.assertEqual(sent,[{'model':'model.gguf','source':'','ngl':0,'ctx':512,'cpu_threads':2,'batch_threads':3,'poll':100}])
    def test_size_budgets_are_bounded_and_distinct(self):
        self.assertEqual(self.adapter._hash_budget(105000000),72)
        self.assertEqual(self.adapter._hash_budget(4_700_000_000),600)
        self.assertEqual(self.adapter._load_budget(105000000),90)
        self.assertEqual(self.adapter._load_budget(4_700_000_000),896)
        with self.assertRaises(a.ClusterError): self.adapter._hash_budget(True)
    def test_expired_start_deadline_blocks_mutation(self):
        self.adapter.operation_deadline=0
        with self.assertRaisesRegex(a.ClusterError,'start_deadline_exceeded'): self.adapter.claim_all(['a'])
        self.assertEqual(self.reg.leases,{})
        from unittest.mock import patch
        self.adapter.operation_deadline=102
        with patch.object(a.time,'monotonic',return_value=100): self.assertEqual(self.adapter._phase_budget(600),2)
    def test_deadline_crossed_during_active_state_save_raises(self):
        from unittest.mock import patch
        self.adapter.operation_deadline=102
        with patch.object(a.time,'monotonic',side_effect=[100,103]):
            with self.assertRaisesRegex(a.ClusterError,'start_deadline_exceeded'): self.adapter.save_state('active',{},None)
    def test_runtime_arguments_match_split_and_context(self):
        plan={'rpc':'192.168.1.2:50052','ngl':20,'ts':'20','context_tokens':512}
        cmd=['binary','--rpc',plan['rpc'],'-ngl','21','-ts','20','-ot','^(output|output_norm|token_embd)[.]weight$=CPU','-c','512']
        self.adapter._verify_plan_argv(cmd,plan)
        for invalid in (cmd[:-1]+['1024'],[x if x!='21' else '20' for x in cmd],[x if x!='20' else '19' for x in cmd]):
            with self.assertRaises(a.ClusterError): self.adapter._verify_plan_argv(invalid,plan)
        self.adapter._verify_plan_argv(['binary','-c','512'],dict(plan,rpc='',ngl=0,ts=''))
    def test_cpu_tuning_argv_and_strict_capability(self):
        plan={'rpc':'','ngl':0,'ts':'','context_tokens':512,'coordinator_device_id':'a','_bindings':{'a':{'serial':'a','model':'a','transport':'192.168.1.1:1234','ports':{'rpc':50052,'status':50053,'api':8080,'bench':50059}}}}
        tuning={'cpu_threads':2,'batch_threads':3,'poll':100}; plan['coordinator_tuning']=tuning
        cmd=['binary','-c','512','-t','2','-tb','3','--poll','100']
        self.adapter._verify_plan_argv(cmd,plan)
        for invalid in (cmd[:-1]+['0'],cmd[:-3]+['4']+cmd[-2:],cmd[:-5]+['1']+cmd[-4:]):
            with self.assertRaises(a.ClusterError): self.adapter._verify_plan_argv(invalid,plan)
        self.runtime.getjson=lambda url:{'coordinator_cpu_tuning':{'supported':True,'max_threads':4,'default_cpu_threads':4,'default_batch_threads':4,'default_poll':100}}
        self.assertEqual(tuning,self.adapter.validate_coordinator_tuning(plan,tuning))
        partial={'cpu_threads':2}; partial_plan=dict(plan,coordinator_tuning=partial)
        self.assertEqual(partial,self.adapter.validate_coordinator_tuning(plan,partial))
        self.adapter._verify_plan_argv(['binary','-c','512','-t','2'],partial_plan)
        with self.assertRaises(a.ClusterError): self.adapter._verify_plan_argv(['binary','-c','512','-t','3'],partial_plan)
        self.runtime.getjson=lambda url:{'coordinator_cpu_tuning':{'supported':False}}
        with self.assertRaisesRegex(a.ClusterError,'unsupported'): self.adapter.validate_coordinator_tuning(plan,tuning)
        self.runtime.getjson=lambda url:{'coordinator_cpu_tuning':{'supported':True,'max_threads':4,'default_cpu_threads':4,'default_batch_threads':4,'default_poll':100}}
        for bad in ({},{'cpu_threads':True},{'cpu_threads':5},{'cpu_threads':1,'unknown':1}):
            with self.assertRaises(a.ClusterError): self.adapter.validate_coordinator_tuning(plan,bad)
    def test_uncertain_state_cannot_auto_recover(self):
        self.adapter.claim_all(['a','b']); self.adapter.save_state('uncertain',{'x':1},'timeout')
        with self.assertRaises(a.ClusterError): self.adapter.recover_unstarted_claims()
        self.assertEqual(set(self.reg.leases),{'a','b'})
if __name__=='__main__': unittest.main()

















