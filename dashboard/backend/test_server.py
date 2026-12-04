import importlib.util, ipaddress, json, sys, types, unittest
from pathlib import Path
registry=types.ModuleType('registry'); registry.Registry=lambda path: types.SimpleNamespace(root=Path(path).parent); registry.lock=lambda *a,**k: None
adb=types.ModuleType('adb'); adb.Adb=object; adb.AdbError=type('AdbError',(RuntimeError,),{})
fleet=types.ModuleType('fleet'); fleet.physical_identity=lambda *a: None
sys.modules.update(registry=registry,adb=adb,fleet=fleet)
spec=importlib.util.spec_from_file_location('dashboard',Path(__file__).with_name('server.py'))
s=importlib.util.module_from_spec(spec); spec.loader.exec_module(s)
s.UI_SETTINGS['screenOn']=False  # no test may send screen commands to a phone; the tests of that rule switch it on with a stand-in
class ParsingTests(unittest.TestCase):
    def test_display_state_uses_bounded_remote_projection(self):
        from unittest.mock import patch
        panel='DisplayDeviceInfo{"Main": type INTERNAL, state OFF, committedState OFF}'
        with patch.object(s,'adb_run',return_value=panel) as query:
            self.assertEqual(s.screen_state(s.display_state_text('transport')),'off')
        args,kwargs=query.call_args
        self.assertEqual(args[0],'transport');self.assertIn('dumpsys display | grep -E',args[1]);self.assertIn('DisplayDeviceInfo',args[1]);self.assertEqual(kwargs,{'timeout':5})
        with patch.object(s,'adb_run',side_effect=ValueError('oversized')):
            self.assertIsNone(s.display_state_text('transport'))
    def test_planner_budget_is_optional_and_uses_confirmed_local_head(self):
        from unittest.mock import patch
        def device(name,value,stale=False):
            return {'id':name,'metrics':{'memory_available_bytes':{'value':value,'stale':stale}}}
        devices=[device('head',1000),device('worker',1000)]
        core=types.SimpleNamespace(node_budget_bytes=lambda value,head: int(value*(.6 if head else .5))-100)
        cluster={'state':'unconfigured','coordinator_device_id':'head','evidence':{'runtime_stale':False},'assignments':[{'device_id':'head','role':'coordinator','observed':'confirmed'}]}
        with patch.object(s,'CORE',core):
            self.assertEqual(s.planner_policy_budget(devices,devices,cluster),(900,'active_coordinator'))
            self.assertEqual(s.planner_policy_budget(devices,devices,{}),(800,'conservative_workers'))
            self.assertEqual(s.planner_policy_budget([], [device('low',1)], {}),(0,'conservative_workers'))
            self.assertEqual(s.planner_policy_budget([], [device('stale',1000,True)], {}),(None,None))
        with patch.object(s,'CORE',None):self.assertEqual(s.planner_policy_budget(devices,devices,cluster),(None,None))
    def test_physical_foldable_panels_take_priority_over_virtual_displays(self):
        main='DisplayDeviceInfo{"Main": type INTERNAL, state OFF, committedState OFF}'
        cover='DisplayDeviceInfo{"Cover": type INTERNAL, state OFF, committedState OFF}'
        virtual='DisplayDeviceInfo{"Capture": type VIRTUAL, state ON, committedState ON}'
        self.assertEqual(s.screen_state('\n'.join((main,cover,virtual))),'off')
        self.assertEqual(s.screen_state(main.replace('state OFF','state ON')+'\n'+cover),'on')
        self.assertEqual(s.screen_state(main.replace('state OFF','state DOZE_SUSPEND')+'\n'+cover),'doze')
        self.assertEqual(s.screen_state(main.replace('committedState OFF','committedState ON')),'on')
        self.assertEqual(s.screen_state(main.replace('state OFF','state UNKNOWN')),'unknown')
        self.assertEqual(s.screen_state(main.replace('INTERNAL','BUILT_IN')),'off')
        self.assertEqual(s.screen_state('Display State=OFF'),'off')
    def test_public_scope_limit_is_explicit(self):
        import tempfile
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            original=s.REG.root; s.REG.root=root
            try:
                for number in range(33):
                    (root/f'preservation-public-{number:04X}-0000-status.json').write_text(json.dumps({'schema_version':1,'devices':{}}),encoding='utf-8')
                records,truncated=s.read_public_scopes()
            finally:
                s.REG.root=original
        self.assertEqual(len(records),32); self.assertTrue(truncated)

    def test_public_scope_requires_binding_for_receipts_and_hides_uuid(self):
        import datetime,hashlib
        serial='physical'; uuid='ABCD-1234'; physical=hashlib.sha256(serial.encode()).hexdigest(); key=hashlib.sha256((serial+'\0public:'+uuid).encode()).hexdigest()
        stamp=datetime.datetime.now(datetime.timezone.utc).isoformat(); attempt={'identity_sha256':physical,'state':'copying','updated_at':stamp,'unique_verified_paths':15}
        item={'identity_sha256':physical,'attempt':attempt}
        records=[(uuid,{'phone':item},{},{})]
        result=s.source_scopes(s.empty_preservation(),records,'phone',{'serial':serial})
        self.assertEqual(result[1]['binding'],'pending'); self.assertEqual(result[1]['attempt']['unique_verified_paths'],15); self.assertIsNone(result[1]['last_verified']); self.assertNotIn(uuid,json.dumps(result))
        item.update(physical_identity_sha256=physical,archive_namespace_sha256=key,volume_uuid=uuid,scope='public_volume_user_files_v2',scope_version=2,status='user_files_complete',user_files_complete=True,shared_storage_complete=False,checked_at=stamp,copied=2,verified_existing=13,pending=0)
        result=s.source_scopes(s.empty_preservation(),records,'phone',{'serial':serial}); self.assertEqual(result[1]['binding'],'confirmed'); self.assertTrue(result[1]['last_verified']['user_files_complete'])
        self.assertEqual(len(s.source_scopes(s.empty_preservation(),records,'phone',{'serial':'other'})),1)
    def test_source_scopes_retain_all_sanitized_accepted_gaps(self):
        internal=s.empty_preservation(); internal.update(accepted_gap='missing_source',accepted_pending=7205,accepted_gaps=[{'kind':'missing_source','count':7205},{'kind':'unreadable_source','count':7}])
        scope=s.source_scopes(internal,[],'phone',{'serial':'physical'})[0]
        self.assertEqual(scope['accepted_gaps'],[{'kind':'missing_source','count':7205},{'kind':'unreadable_source','count':7}])
        self.assertNotIn('path_sha256',json.dumps(scope)); self.assertNotIn('pending_reason_sha256',json.dumps(scope))
    def test_catalog_hash_has_process_deadline(self):
        import subprocess
        with unittest.mock.patch.object(s.subprocess,'run',side_effect=subprocess.TimeoutExpired('catalog',60)) as run:
            with self.assertRaises(subprocess.TimeoutExpired): s.bounded_catalog(Path('models'))
        self.assertEqual(run.call_args.kwargs['timeout'],60)
        def result(*args,**kwargs): kwargs['stdout'].write(b'[]')
        with unittest.mock.patch.object(s.subprocess,'run',side_effect=result):
            self.assertEqual(s.bounded_catalog(Path('models')),[])
    def test_thermal_requires_summary(self):
        self.assertEqual(s.thermal('Thermal Status: 3\n'),3)
        self.assertIsNone(s.thermal('Temperature{mStatus=0}'))
        self.assertIsNone(s.thermal('Thermal Status: 8'))
    def test_private_tailnet(self):
        self.assertTrue(s.private_ip(ipaddress.ip_address('100.64.0.10')))
        self.assertFalse(s.private_ip(ipaddress.ip_address('8.8.8.8')))
    def test_pending_and_retained_values(self):
        d,p=s.collect_one(('new',None,{}),None,False)
        self.assertEqual(d['state'],'pending'); self.assertIsNone(d['metrics']['loaded_model']['value'])
        import hashlib
        old={'_identity_hash':hashlib.sha256(b'physical').hexdigest(),'_transport_hash':hashlib.sha256(b'8.8.8.8:5555').hexdigest(),'last_seen_at':'2026-01-01T00:00:00Z','metrics':{'battery_percent':s.metric(55,'test','2026-01-01T00:00:00Z')}}
        d,p=s.collect_one(('new','8.8.8.8:5555',{'serial':'physical'}),old,False)
        self.assertTrue(d['metrics']['battery_percent']['stale']); self.assertEqual(d['metrics']['battery_percent']['value'],55)
    def test_internal_storage_parser_and_fresh_online_aggregate(self):
        self.assertEqual(s.data_filesystem('Filesystem 1K-blocks Used Available Use% Mounted on\n/dev/block/dm-1 100 30 65 32% /data\n'),(102400,30720,66560))
        self.assertEqual(s.data_filesystem('Filesystem 1K-blocks Used Available Use% Mounted on\n/dev/block/dm-1 100 30 65 32% /data/user/0\n'),(102400,30720,66560))
        self.assertEqual(s.data_filesystem('/dev/block/dm-56 109235164 18032144 91071948 17% /storage/emulated/0/Android/obb\n'),(111856807936,18464915456,93257674752))
        self.assertEqual(s.data_filesystem('/dev/block/dm-44 53286912 52538140 617700 99% /storage/emulated/0/Android/obb\n'),(54565797888,53799055360,632524800))
        self.assertEqual(s.data_filesystem('Filesystem       1K-blocks     Used Available Use% Mounted on\n/dev/block/dm-11 114723660 20029192  94563396  18% /storage/emulated/0/tencent\n'),(117477027840,20509892608,96832917504))
        self.assertIsNone(s.data_filesystem('/dev/block/dm-11 100 30 65 32% /storage/emulated/0/../other\n'))
        self.assertIsNone(s.data_filesystem('/dev/block/dm-11 100 30 65 32% /storage/emulated/10/tencent\n'))
        self.assertIsNone(s.data_filesystem('Filesystem 1K-blocks Used Available Use% Mounted on\n/dev/block/dm-1 100 90 20 90% /data\n'))
        def device(name,state='online',stale=False):
            metrics={key:s.metric() for key in s.METRICS}
            for key,value in [('storage_total_bytes',100),('storage_used_bytes',30),('storage_available_bytes',65)]: metrics[key]=s.metric(value,'adb:df -k /data','2026-12-03T10:00:00Z',stale)
            return {'id':name,'state':state,'metrics':metrics}
        aggregate=s.internal_storage_snapshot([device('fresh'),device('stale',stale=True),device('offline','offline')])
        self.assertEqual((aggregate['total_bytes'],aggregate['used_bytes'],aggregate['available_bytes']),(100,30,65)); self.assertEqual(aggregate['included_device_ids'],['fresh']); self.assertTrue(aggregate['partial'])
        self.assertEqual({item['reason'] for item in aggregate['excluded']},{'stale','offline'})
        offline_only=s.internal_storage_snapshot([device('offline','offline')])
        self.assertIsNone(offline_only['available_bytes']); self.assertTrue(offline_only['partial']); self.assertEqual(offline_only['included_device_ids'],[])
        for state in ('offline','thermal_hold','unknown'):
            self.assertTrue(s.internal_storage_snapshot([device('fresh'),device(state,state)])['partial'])
        self.assertFalse(s.internal_storage_snapshot([device('fresh'),device('placeholder','pending')])['partial'])

class HTTPTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import threading
        s.HOSTS={'127.0.0.1'}; s.PEERS=[ipaddress.ip_network('127.0.0.0/8')]
        cls.http=s.ThreadingHTTPServer(('127.0.0.1',0),s.Handler)
        cls.thread=threading.Thread(target=cls.http.serve_forever,daemon=True); cls.thread.start()
    @classmethod
    def tearDownClass(cls): cls.http.shutdown(); cls.http.server_close(); cls.thread.join()
    def request(self,method,path,body=None,headers=None):
        import http.client
        c=http.client.HTTPConnection('127.0.0.1',self.http.server_port,timeout=2)
        c.request(method,path,body,headers or {'Host':'127.0.0.1'}); r=c.getresponse(); result=(r.status,r.read()); c.close(); return result
    def test_health_and_host(self):
        self.assertEqual(self.request('GET','/api/health')[0],200)
        self.assertEqual(self.request('GET','/api/health',headers={'Host':'evil.example'})[0],403)
    def test_invalid_chat_and_origin(self):
        h={'Host':'127.0.0.1','Origin':'http://evil.example','Content-Type':'application/json'}
        self.assertEqual(self.request('POST','/api/chat','{}',h)[0],403)
        h['Origin']='http://127.0.0.1'
        self.assertEqual(self.request('POST','/api/chat','{"device_id":"X","messages":[],"url":"bad"}',h)[0],400)
    def test_changed_transport_does_not_send_prompt(self):
        import contextlib, unittest.mock
        class RegistryChanged:
            def device_lock(self,*a,**k): return contextlib.nullcontext()
            def lease(self,*a): return None
            def read(self): return {'head':'100.64.0.2:5555'}
            def device_identity(self,n): return {'serial':'abc'}
        private={'head':{'verified':True,'eligible':True,'identity':{'serial':'abc'},'transport':'100.64.0.1:5555','addresses':['100.64.0.1'],'ports':dict(s.DEFAULT_PORTS),'model':'model'}}
        snapshot={'devices':[{'id':'head','state':'online'}]}
        outgoing=[]
        with unittest.mock.patch.multiple(s,REG=RegistryChanged(),PRIVATE=private,CACHE=snapshot,Adb=lambda **k:None,physical_identity=lambda *a:{'serial':'abc'},read_device_ports=lambda *a:dict(s.DEFAULT_PORTS),coordinator_command=lambda *a:['llama','-m','model'],phone_open=lambda *a,**k:outgoing.append(a)):
            body='{"device_id":"head","messages":[{"role":"user","content":"secret prompt"}]}'
            headers={'Host':'127.0.0.1','Origin':'http://127.0.0.1','Content-Type':'application/json'}
            status,_=self.request('POST','/api/chat',body,headers)
        self.assertEqual(status,409); self.assertEqual(outgoing,[])
    def test_managed_chat_uses_fresh_controller_borrow_not_stale_cache(self):
        import unittest.mock,io
        selected={'transport':'100.64.0.1:5555','model':'/fresh.gguf','ports':{'api':8080}}
        class Response(io.BytesIO):
            def __init__(self):
                super().__init__(json.dumps({'choices':[{'message':{'content':'ok'}}]}).encode())
                self.fp=types.SimpleNamespace(raw=types.SimpleNamespace(_sock=object()))
        opened=[]
        def open_req(*a,**k): opened.append(1); return Response()
        def borrow(name):
            if name!='head': raise ValueError('not_coordinator')
            return selected,['serial']
        control=types.SimpleNamespace(data={'state':'active'},borrow_chat=unittest.mock.Mock(side_effect=borrow))
        headers={'Host':'127.0.0.1','Origin':'http://127.0.0.1','Content-Type':'application/json'}
        def body(name): return json.dumps({'device_id':name,'messages':[{'role':'user','content':'hello'}]})
        stale={'head':{'verified':False,'eligible':False,'model':None}}
        with unittest.mock.patch.multiple(s,CONTROL=control,PRIVATE=stale,CACHE={'devices':[{'id':'head','state':'unknown'}]},phone_open=open_req,monitor_disconnect=lambda *a:None):
            status,raw=self.request('POST','/api/chat',body('head'),headers)
            self.assertEqual((status,json.loads(raw)['content']),(200,'ok'))
            stale['head']['model']='/old.gguf'
            self.assertEqual(self.request('POST','/api/chat',body('head'),headers)[0],200)
            self.assertEqual(self.request('POST','/api/chat',body('other'),headers)[0],409)
            control.borrow_chat.side_effect=ValueError('fresh_identity_failed')
            status,raw=self.request('POST','/api/chat',body('head'),headers)
            self.assertEqual((status,json.loads(raw)),(409,{'error':'unavailable_or_busy','reason':'fresh_identity_failed'}))
            control.borrow_chat.side_effect=ValueError('free text with a path /data/x')
            self.assertEqual(json.loads(self.request('POST','/api/chat',body('head'),headers)[1])['reason'],'ValueError')
            self.assertEqual(self.request('POST','/api/chat',json.dumps({'device_id':'head','messages':[{'role':'user','content':'hello'}],'route':'sideways'}),headers)[0],400)
            # a phone that is too warm right after an answer: the request waits and then runs
            control.borrow_chat.side_effect=[ValueError('thermal_hold'),ValueError('thermal_hold'),(selected,['serial'])]
            with unittest.mock.patch.multiple(s,CHAT_COOL_STEP=0.01):
                status,raw=self.request('POST','/api/chat',body('head'),headers)
            self.assertEqual((status,json.loads(raw)['content'],len(opened)),(200,'ok',3))
            # it stays too warm: refused with that reason once the wait is over
            control.borrow_chat.side_effect=ValueError('thermal_hold')
            with unittest.mock.patch.multiple(s,CHAT_COOL_STEP=0.01,CHAT_COOL_WAIT=0.05):
                status,raw=self.request('POST','/api/chat',body('head'),headers)
            self.assertEqual((status,json.loads(raw)['reason'],len(opened)),(409,'thermal_hold',3))
        self.assertEqual(len(opened),3)
        with unittest.mock.patch.multiple(s,CONTROL=None,PRIVATE=stale,CACHE={'devices':[{'id':'head','state':'online'}]},phone_open=open_req):
            self.assertEqual(self.request('POST','/api/chat',body('head'),headers)[0],409)
        self.assertEqual(len(opened),3)

    def test_cluster_state_scrubs_internal_plan_and_tokens(self):
        import unittest.mock,json
        plan={'model':{'id':'x.gguf','sha256':'hash','layer_bytes':[123]},'rpc':'192.168.1.2:50052','assignments':[],'coordinator_device_id':'a'}
        ctrl=types.SimpleNamespace(data={'state':'active','plan':plan,'actor':'secret-owner','token':'secret-token','error':None})
        with unittest.mock.patch.multiple(s,CONTROL=ctrl,CORE=object(),CACHE={'cluster':{'state':'unknown'}}):
            status,raw=self.request('GET','/api/cluster/state')
        self.assertEqual(status,200); self.assertNotIn(b'secret',raw); self.assertNotIn(b'192.168.1.2',raw); self.assertNotIn(b'layer_bytes',raw)
    def test_coordinator_tuning_capability_is_read_only_and_bounded(self):
        import unittest.mock
        control=types.SimpleNamespace(coordinator_tuning_capability=lambda name:{'supported':True,'max_threads':8,'default_cpu_threads':6,'default_batch_threads':8,'default_poll':100})
        with unittest.mock.patch.multiple(s,CONTROL=control):
            status,raw=self.request('GET','/api/cluster/coordinator-tuning?device_id=head')
            self.assertEqual(status,200); self.assertEqual(json.loads(raw)['max_threads'],8)
            self.assertEqual(self.request('GET','/api/cluster/coordinator-tuning?device_id=head&device_id=other')[0],400)
    def test_managed_benchmark_returns_actual_timing_without_content(self):
        import unittest.mock,io,hashlib
        plan={'coordinator_device_id':'head','context_tokens':512,'model':{'sha256':'a'*64},'assignments':[{'device_id':'head'}]}
        selected={'transport':'100.64.0.1:5555','model':'/m.gguf','ports':{'api':8080},'generation_hash':'b'*64}
        control=types.SimpleNamespace(data={'state':'active','instance_id':'opaque'},load_active_plan=lambda:plan,borrow_chat=lambda name:(selected,['serial']),_require_runtime_identity=lambda *a:None)
        data={'content':'synthetic result','timings':{'prompt_n':12,'predicted_n':128,'prompt_ms':50.0,'predicted_ms':4000.0}}
        class Response(io.BytesIO):
            def __init__(self): super().__init__(json.dumps(data).encode()); self.response=types.SimpleNamespace(fp=types.SimpleNamespace(raw=types.SimpleNamespace(_sock=object())))
        observed=[]
        def open_req(req,timeout,deadline): observed.append(json.loads(req.data)); return Response()
        headers={'Host':'127.0.0.1','Origin':'http://127.0.0.1','Content-Type':'application/json'}
        safe_telemetry=lambda *a:[{'battery_percent':50,'thermal_status':0}]
        with unittest.mock.patch.multiple(s,CONTROL=control,CORE=object(),phone_open=open_req,monitor_disconnect=lambda *a:None,sample_managed_telemetry=safe_telemetry):
            status,raw=self.request('POST','/api/cluster/benchmark','{"device_id":"head","expected_instance_id":"opaque"}',headers)
        result=json.loads(raw); self.assertEqual(status,200); self.assertEqual(result['output_tokens'],128); self.assertEqual(result['tokens_per_second'],32); self.assertNotIn(b'synthetic result',raw)
        self.assertEqual(observed[0]['n_predict'],128); self.assertEqual(observed[0]['temperature'],0); self.assertEqual(observed[0]['seed'],1); self.assertFalse(observed[0]['cache_prompt']); self.assertTrue(observed[0]['ignore_eos'])
        data['timings']['predicted_n']=127
        with unittest.mock.patch.multiple(s,CONTROL=control,CORE=object(),phone_open=open_req,monitor_disconnect=lambda *a:None,sample_managed_telemetry=safe_telemetry):
            self.assertEqual(self.request('POST','/api/cluster/benchmark','{"device_id":"head","expected_instance_id":"opaque"}',headers)[0],502)
        data['timings']['predicted_n']=128; data['timings']['prompt_n']=500
        with unittest.mock.patch.multiple(s,CONTROL=control,CORE=object(),phone_open=open_req,monitor_disconnect=lambda *a:None,sample_managed_telemetry=safe_telemetry):
            self.assertEqual(self.request('POST','/api/cluster/benchmark','{"device_id":"head","expected_instance_id":"opaque"}',headers)[0],502)
    def test_cache_probe_sse_requires_terminal_tokens_and_does_not_retain_text(self):
        import io,time
        progress_event={'index':0,'content':'','tokens':[0],'stop':False,'id_slot':0,'tokens_predicted':0,'tokens_evaluated':40,'prompt_progress':{'total':40,'cache':12,'processed':12,'time_ms':0}}
        events=[progress_event]+[{'content':'x','tokens':[index]} for index in range(128)]
        events.append({'stop':True,'tokens_cached':168,'tokens_evaluated':40,'timings':{'predicted_n':128,'prompt_ms':5,'predicted_ms':9}})
        raw=b''.join(b'data: '+json.dumps(event).encode()+b'\n\n' for event in events)
        result=s.cache_probe_sse(io.BytesIO(raw),time.monotonic(),time.monotonic()+2,512)
        self.assertTrue(result['token_ids_exact']); self.assertEqual(result['output_tokens'],128); self.assertEqual(result['prompt_reuse_tokens'],12); self.assertEqual(result['kv_resident_tokens'],168)
        self.assertNotIn('content',result); self.assertIsNotNone(result['inter_token_p95_ms'])
        progress=b'data: '+json.dumps({'timings':{'prompt_n':1}}).encode()+b'\n\n'+raw
        self.assertIsNotNone(s.cache_probe_sse(io.BytesIO(progress),time.monotonic(),time.monotonic()+2,512)['inter_token_p95_ms'])
        bad=b'data: '+json.dumps({'stop':True,'tokens_cached':0,'timings':{'predicted_n':128}}).encode()+b'\n\n'
        with self.assertRaises(ValueError): s.cache_probe_sse(io.BytesIO(bad),time.monotonic(),time.monotonic()+2,512)
        with self.assertRaises(ValueError): s.cache_probe_sse(io.BytesIO(raw+b'data: {"error":"bad"}\n\n'),time.monotonic(),time.monotonic()+2,512)
        no_progress=b''.join(b'data: '+json.dumps(event).encode()+b'\n\n' for event in events[1:])
        with self.assertRaises(ValueError): s.cache_probe_sse(io.BytesIO(no_progress),time.monotonic(),time.monotonic()+2,512)
        malformed=b'data: '+json.dumps(dict(progress_event,prompt_progress={'total':40,'cache':41,'processed':40,'time_ms':0})).encode()+b'\n\n'+raw
        with self.assertRaises(ValueError): s.cache_probe_sse(io.BytesIO(malformed),time.monotonic(),time.monotonic()+2,512)
        inconsistent=b'data: '+json.dumps(dict(progress_event,prompt_progress={'total':41,'cache':12,'processed':12,'time_ms':0})).encode()+b'\n\n'+raw
        with self.assertRaises(ValueError): s.cache_probe_sse(io.BytesIO(inconsistent),time.monotonic(),time.monotonic()+2,512)
        old_alias=b'data: '+json.dumps(dict(progress_event,progress={'total':40,'cache':12,'processed':12,'time_ms':0})).encode()+b'\n\n'+raw
        with self.assertRaises(ValueError): s.cache_probe_sse(io.BytesIO(old_alias),time.monotonic(),time.monotonic()+2,512)
        for bad_stop in ({'stop':None},{'stop':0},{'stop':'missing'}):
            sentinel=dict(progress_event); sentinel.update(bad_stop)
            if bad_stop['stop']=='missing': sentinel.pop('stop')
            wire=b'data: '+json.dumps(sentinel).encode()+b'\n\n'+b''.join(b'data: '+json.dumps(event).encode()+b'\n\n' for event in events[1:])
            with self.assertRaises(ValueError): s.cache_probe_sse(io.BytesIO(wire),time.monotonic(),time.monotonic()+2,512)
        late_progress=dict(progress_event,prompt_progress={'total':40,'cache':0,'processed':0,'time_ms':0})
        late=b'data: '+json.dumps({'content':'x','tokens':[1]}).encode()+b'\n\n'+b'data: '+json.dumps(late_progress).encode()+b'\n\n'+b'data: '+json.dumps({'stop':True,'tokens_cached':168,'tokens_evaluated':40,'timings':{'predicted_n':128,'prompt_ms':5,'predicted_ms':9}}).encode()+b'\n\n'
        with self.assertRaises(ValueError): s.cache_probe_sse(io.BytesIO(late),time.monotonic(),time.monotonic()+2,512)
    def test_cache_probe_fixed_profile_uses_sse_and_cold_cache_guard(self):
        import unittest.mock,io
        plan={'coordinator_device_id':'head','context_tokens':512,'model':{'sha256':'a'*64},'assignments':[{'device_id':'head'}]}
        selected={'transport':'100.64.0.1:5555','model':'/m.gguf','ports':{'api':8080},'generation_hash':'b'*64}
        control=types.SimpleNamespace(data={'state':'active','instance_id':'opaque'},load_active_plan=lambda:plan,borrow_chat=lambda name:(selected,['serial']),_require_runtime_identity=lambda *a:None)
        events=[{'index':0,'content':'','tokens':[0],'stop':False,'id_slot':0,'tokens_predicted':0,'tokens_evaluated':40,'prompt_progress':{'total':40,'cache':0,'processed':0,'time_ms':0}}]+[{'content':'x','tokens':[index]} for index in range(128)]+[{'stop':True,'tokens_cached':168,'tokens_evaluated':40,'timings':{'predicted_n':128,'prompt_ms':5,'predicted_ms':9}}]
        class Response(io.BytesIO):
            def __init__(self): super().__init__(b''.join(b'data: '+json.dumps(event).encode()+b'\n\n' for event in events)); self.response=types.SimpleNamespace(fp=types.SimpleNamespace(raw=types.SimpleNamespace(_sock=object())))
        sent=[]
        def open_req(req,timeout,deadline): sent.append(json.loads(req.data)); return Response()
        headers={'Host':'127.0.0.1','Origin':'http://127.0.0.1','Content-Type':'application/json'}
        with unittest.mock.patch.multiple(s,CONTROL=control,CORE=object(),phone_open=open_req,monitor_disconnect=lambda *a:None,sample_managed_telemetry=lambda *a:[{'battery_percent':50,'thermal_status':0}]):
            status,raw=self.request('POST','/api/cluster/benchmark','{"device_id":"head","expected_instance_id":"opaque","cache_profile":"cache_cold"}',headers)
        result=json.loads(raw); self.assertEqual(status,200); self.assertEqual(result['cache_profile'],'cache_cold'); self.assertFalse(sent[0]['cache_prompt']); self.assertTrue(sent[0]['stream']); self.assertTrue(sent[0]['return_tokens']); self.assertNotIn(b'content',raw)
    def test_benchmark_rejects_unmanaged_and_client_prompt(self):
        import unittest.mock
        control=types.SimpleNamespace(data={'state':'stopped'})
        headers={'Host':'127.0.0.1','Origin':'http://127.0.0.1','Content-Type':'application/json'}
        with unittest.mock.patch.multiple(s,CONTROL=control,CORE=object()):
            self.assertEqual(self.request('POST','/api/cluster/benchmark','{"device_id":"head","expected_instance_id":"opaque"}',headers)[0],409)
            self.assertEqual(self.request('POST','/api/cluster/benchmark','{"device_id":"head","prompt":"bad"}',headers)[0],400)
    def test_benchmark_low_or_unknown_prebattery_never_opens_completion(self):
        import unittest.mock
        plan={'coordinator_device_id':'head','context_tokens':512,'model':{'sha256':'a'*64},'assignments':[{'device_id':'head'}]}
        selected={'transport':'100.64.0.1:5555','model':'/m.gguf','ports':{'api':8080},'generation_hash':'b'*64}
        control=types.SimpleNamespace(data={'state':'active','instance_id':'opaque'},load_active_plan=lambda:plan,borrow_chat=lambda name:(selected,['serial']))
        headers={'Host':'127.0.0.1','Origin':'http://127.0.0.1','Content-Type':'application/json'}; opened=[]
        with unittest.mock.patch.multiple(s,CONTROL=control,CORE=object(),phone_open=lambda *a,**k:opened.append(a),sample_managed_telemetry=lambda *a:[{'battery_percent':19}]):
            status,raw=self.request('POST','/api/cluster/benchmark','{"device_id":"head","expected_instance_id":"opaque"}',headers)
        self.assertEqual((status,json.loads(raw)),(409,{'error':'battery_insufficient'})); self.assertEqual(opened,[])
    def test_benchmark_precheck_timeout_never_dispatches_completion(self):
        import unittest.mock
        plan={'coordinator_device_id':'head','context_tokens':512,'model':{'sha256':'a'*64},'assignments':[{'device_id':'head'}]}
        selected={'transport':'100.64.0.1:5555','model':'/m.gguf','ports':{'api':8080},'generation_hash':'b'*64,'worker_proofs':[]}
        control=types.SimpleNamespace(data={'state':'active','instance_id':'opaque'},load_active_plan=lambda:plan,borrow_chat=lambda name:(selected,['serial']))
        headers={'Host':'127.0.0.1','Origin':'http://127.0.0.1','Content-Type':'application/json'}; opened=[]
        with unittest.mock.patch.multiple(s,CONTROL=control,CORE=object(),phone_open=lambda *a,**k:opened.append(a),sample_managed_telemetry=unittest.mock.Mock(side_effect=TimeoutError())):
            status,raw=self.request('POST','/api/cluster/benchmark','{"device_id":"head","expected_instance_id":"opaque"}',headers)
        self.assertEqual((status,json.loads(raw)),(504,{'error':'preflight_telemetry_timeout'})); self.assertEqual(opened,[])
    def test_benchmark_borrow_timeout_never_dispatches_completion(self):
        import unittest.mock
        plan={'coordinator_device_id':'head','context_tokens':512,'model':{'sha256':'a'*64},'assignments':[{'device_id':'head'}]}
        control=types.SimpleNamespace(data={'state':'active','instance_id':'opaque'},load_active_plan=lambda:plan,borrow_chat=unittest.mock.Mock(side_effect=TimeoutError()))
        headers={'Host':'127.0.0.1','Origin':'http://127.0.0.1','Content-Type':'application/json'}; opened=[]
        with unittest.mock.patch.multiple(s,CONTROL=control,CORE=object(),phone_open=lambda *a,**k:opened.append(a)):
            status,raw=self.request('POST','/api/cluster/benchmark','{"device_id":"head","expected_instance_id":"opaque"}',headers)
        self.assertEqual((status,json.loads(raw)),(504,{'error':'preflight_timeout'})); self.assertEqual(opened,[])
    def test_benchmark_upstream_reset_and_deadline_return_structured_errors(self):
        import unittest.mock,io,http.client,time
        plan={'coordinator_device_id':'head','context_tokens':512,'model':{'sha256':'a'*64},'assignments':[{'device_id':'head'}]}
        selected={'transport':'100.64.0.1:5555','model':'/m.gguf','ports':{'api':8080},'generation_hash':'b'*64,'worker_proofs':[]}
        control=types.SimpleNamespace(data={'state':'active','instance_id':'opaque'},load_active_plan=lambda:plan,borrow_chat=lambda name:(selected,['serial']))
        expired=[False]; actual_monotonic=time.monotonic
        class Response(io.BytesIO):
            def __init__(self): super().__init__(); self.response=types.SimpleNamespace(fp=types.SimpleNamespace(raw=types.SimpleNamespace(_sock=object())))
            def read(self,*args):
                expired[0]=expire_on_read
                raise http.client.RemoteDisconnected('upstream closed')
        headers={'Host':'127.0.0.1','Origin':'http://127.0.0.1','Content-Type':'application/json'}
        for expire_on_read,expected in ((False,(502,{'error':'completion_unavailable'})),(True,(504,{'error':'completion_timeout'}))):
            expired[0]=False
            with unittest.mock.patch.multiple(s,CONTROL=control,CORE=object(),phone_open=lambda *a,**k:Response(),monitor_disconnect=lambda *a:None,sample_managed_telemetry=lambda *a:[{'battery_percent':50,'thermal_status':0}]):
                with unittest.mock.patch.object(s.time,'monotonic',side_effect=lambda:actual_monotonic()+(181 if expired[0] else 0)):
                    status,raw=self.request('POST','/api/cluster/benchmark','{"device_id":"head","expected_instance_id":"opaque"}',headers)
            self.assertEqual((status,json.loads(raw)),expected)

    def test_benchmark_postcheck_timeout_is_not_completion_timeout(self):
        import unittest.mock,io
        plan={'coordinator_device_id':'head','context_tokens':512,'model':{'sha256':'a'*64},'assignments':[{'device_id':'head'}]}
        selected={'transport':'100.64.0.1:5555','model':'/m.gguf','ports':{'api':8080},'generation_hash':'b'*64,'worker_proofs':[]}
        control=types.SimpleNamespace(data={'state':'active','instance_id':'opaque'},load_active_plan=lambda:plan,borrow_chat=lambda name:(selected,['serial']),_require_runtime_identity=lambda *a:None)
        data={'content':'synthetic result','timings':{'prompt_n':12,'predicted_n':128,'prompt_ms':50.0,'predicted_ms':4000.0}}
        class Response(io.BytesIO):
            def __init__(self): super().__init__(json.dumps(data).encode()); self.response=types.SimpleNamespace(fp=types.SimpleNamespace(raw=types.SimpleNamespace(_sock=object())))
        telemetry=unittest.mock.Mock(side_effect=[[{'battery_percent':50,'thermal_status':0}],TimeoutError()])
        headers={'Host':'127.0.0.1','Origin':'http://127.0.0.1','Content-Type':'application/json'}
        with unittest.mock.patch.multiple(s,CONTROL=control,CORE=object(),phone_open=lambda *a,**k:Response(),monitor_disconnect=lambda *a:None,sample_managed_telemetry=telemetry):
            status,raw=self.request('POST','/api/cluster/benchmark','{"device_id":"head","expected_instance_id":"opaque"}',headers)
        self.assertEqual((status,json.loads(raw)),(504,{'error':'postcheck_timeout'}))
    def test_benchmark_runtime_identity_timeout_is_postcheck(self):
        import unittest.mock,io
        plan={'coordinator_device_id':'head','context_tokens':512,'model':{'sha256':'a'*64},'assignments':[{'device_id':'head'}]}
        selected={'transport':'100.64.0.1:5555','model':'/m.gguf','ports':{'api':8080},'generation_hash':'b'*64,'worker_proofs':[]}
        control=types.SimpleNamespace(data={'state':'active','instance_id':'opaque'},load_active_plan=lambda:plan,borrow_chat=lambda name:(selected,['serial']),_require_runtime_identity=unittest.mock.Mock(side_effect=TimeoutError()))
        data={'content':'synthetic result','timings':{'prompt_n':12,'predicted_n':128,'prompt_ms':50.0,'predicted_ms':4000.0}}
        class Response(io.BytesIO):
            def __init__(self): super().__init__(json.dumps(data).encode()); self.response=types.SimpleNamespace(fp=types.SimpleNamespace(raw=types.SimpleNamespace(_sock=object())))
        headers={'Host':'127.0.0.1','Origin':'http://127.0.0.1','Content-Type':'application/json'}
        with unittest.mock.patch.multiple(s,CONTROL=control,CORE=object(),phone_open=lambda *a,**k:Response(),monitor_disconnect=lambda *a:None,sample_managed_telemetry=lambda *a:[{'battery_percent':50,'thermal_status':0}]):
            status,raw=self.request('POST','/api/cluster/benchmark','{"device_id":"head","expected_instance_id":"opaque"}',headers)
        self.assertEqual((status,json.loads(raw)),(504,{'error':'postcheck_timeout'}))
    def test_instance_mismatch_never_calls_stop_or_benchmark(self):
        import unittest.mock
        control=types.SimpleNamespace(data={'state':'active','instance_id':'new'})
        core=types.SimpleNamespace(Controller=lambda *_:self.fail('unexpected controller mutation'))
        headers={'Host':'127.0.0.1','Origin':'http://127.0.0.1','Content-Type':'application/json'}
        with unittest.mock.patch.multiple(s,CONTROL=control,CORE=core):
            self.assertEqual(self.request('POST','/api/cluster/stop','{"expected_instance_id":"old"}',headers)[0],409)
            self.assertEqual(self.request('POST','/api/cluster/benchmark','{"device_id":"head","expected_instance_id":"old"}',headers)[0],409)
    def test_screen_state_unknown_is_not_off(self):
        self.assertEqual(s.screen_state('mScreenState=OFF'),'off')
        self.assertEqual(s.screen_state('mScreenState=DOZE_SUSPEND'),'doze')
        self.assertEqual(s.screen_state('mScreenState=ON'),'on')
        self.assertEqual(s.screen_state('unrecognized'),'unknown')
        self.assertEqual(s.screen_state('mScreenState=OFF\nmScreenState=ON'),'unknown')
    def test_cluster_rejects_cross_origin_and_unsafe_input(self):
        import unittest.mock
        headers={'Host':'127.0.0.1','Origin':'http://evil.example','Content-Type':'application/json'}
        self.assertEqual(self.request('POST','/api/cluster/start','{}',headers)[0],403)
        headers['Origin']='http://127.0.0.1'
        with unittest.mock.patch.multiple(s,CONTROL=object(),CORE=object()):
            status,_=self.request('POST','/api/cluster/start','{"url":"http://attacker"}',headers)
        self.assertEqual(status,409)
    def test_plan_memory_fit_error_is_machine_readable_but_other_errors_remain_generic(self):
        import unittest.mock
        headers={'Host':'127.0.0.1','Origin':'http://127.0.0.1','Content-Type':'application/json'}
        req='{"model_id":"x.gguf","coordinator_device_id":"head","device_ids":["head"],"context_tokens":512}'
        with unittest.mock.patch.multiple(s,CONTROL=object(),CORE=object(),make_cluster_plan=unittest.mock.Mock(side_effect=ValueError('insufficient_per_node_memory'))):
            status,raw=self.request('POST','/api/cluster/plan',req,headers)
        self.assertEqual((status,json.loads(raw)),(409,{'error':'insufficient_per_node_memory'}))
        with unittest.mock.patch.multiple(s,CONTROL=object(),CORE=object(),make_cluster_plan=unittest.mock.Mock(side_effect=ValueError('identity_changed'))):
            status,raw=self.request('POST','/api/cluster/plan',req,headers)
        self.assertEqual((status,json.loads(raw)),(409,{'error':'unavailable_or_invalid'}))
    def test_static_path_and_invalid_history(self):
        self.assertEqual(self.request('GET','/../backend/server.py')[0],404)
        self.assertEqual(self.request('GET','/api/history?device=x&metric=temperature_c&hours=99')[0],400)
    def test_upgrade_asset_and_fresh_null_fresh_history(self):
        import unittest.mock
        metrics={k:s.metric() for k in s.METRICS}; metrics['temperature_c']=s.metric(21,'source','fresh-1')
        device={'id':'phone','_identity_hash':'same','metrics':metrics}
        with unittest.mock.patch.multiple(s,CACHE={'devices':[device]},HISTORY=__import__('collections').defaultdict(lambda:__import__('collections').deque(maxlen=1440)),HISTORY_BINDINGS={}):
            base=__import__('time').time()-120; s.reconcile_history([device]); s.record_history_points([device],'cycle-1',clock=base)
            device['metrics']['temperature_c']=s.metric(21,'source','fresh-1',stale=True); s.record_history_points([device],'cycle-2',clock=base+60)
            device['metrics']['temperature_c']=s.metric(22,'source','fresh-3'); s.record_history_points([device],'cycle-3',clock=base+120)
            status,raw=self.request('GET','/api/history?device=phone&metric=temperature_c&hours=24')
            self.assertEqual(status,200); self.assertEqual(json.loads(raw)['points'],[{'observed_at':'fresh-1','value':21},{'observed_at':'cycle-2','value':None},{'observed_at':'fresh-3','value':22}])
        self.assertEqual(self.request('GET','/upgrade.js')[0],200)



class RuntimeTests(unittest.TestCase):
    def test_cleanup_summary_requires_matching_identity_and_timestamp(self):
        import datetime,hashlib
        now=datetime.datetime(2026,12,2,12,tzinfo=datetime.timezone.utc); ident={'serial':'physical'}; h=hashlib.sha256(b'physical').hexdigest()
        data={'schema_version':1,'devices':{'phone':'applied'},'identity_sha256':{'phone':h},'observed_at':{'phone':'2026-12-02T11:59:00Z'}}
        result=s.cleanup_summary(data,'phone',ident,now); self.assertEqual(result['state'],'applied'); self.assertTrue(result['historical']); self.assertFalse(result['stale']); self.assertNotIn(h,str(result))
        self.assertIsNone(s.cleanup_summary(data,'phone',{'serial':'other'},now))
        data['observed_at']['phone']='2026-12-02T10:00:00Z'; self.assertTrue(s.cleanup_summary(data,'phone',ident,now)['stale'])
        data['devices']['phone']='arbitrary'; self.assertIsNone(s.cleanup_summary(data,'phone',ident,now))
    def test_cleanup_progress_is_identity_bound_sanitized_and_stale(self):
        import datetime,hashlib,tempfile
        now=datetime.datetime(2026,12,2,12,tzinfo=datetime.timezone.utc); ident={'serial':'physical'}; h=hashlib.sha256(b'physical').hexdigest()
        record={'version':1,'slot':'phone','identity_sha256':h,'scope':'internal','state':'running','started_at':'2026-12-02T11:55:00Z','updated_at':'2026-12-02T11:58:00Z','selected_files':9,'unlinked_files':8,'logical_bytes_removed':1234,'held_files':1,'source_recreated':0,'data_free_before_kib':100,'data_free_after_kib':200}
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory); old=s.REG.root; s.REG.root=root
            try:
                (root/'verified-media-cleanup-phone.json').write_text(json.dumps(record),encoding='utf-8')
                result=s.cleanup_progress('phone',ident,now); self.assertEqual(result['unlinked_files'],8); self.assertTrue(result['stale']); self.assertNotIn(h,str(result)); self.assertNotIn('data_free',str(result))
                record['updated_at']='2026-12-02T11:59:50Z'; (root/'verified-media-cleanup-phone.json').write_text(json.dumps(record),encoding='utf-8'); self.assertFalse(s.cleanup_progress('phone',ident,now)['stale'])
                record.pop('data_free_before_kib'); record.pop('data_free_after_kib'); (root/'verified-media-cleanup-phone.json').write_text(json.dumps(record),encoding='utf-8'); self.assertEqual(s.cleanup_progress('phone',ident,now)['state'],'running')
                self.assertIsNone(s.cleanup_progress('phone',{'serial':'other'},now))
                record['state']='unknown'; (root/'verified-media-cleanup-phone.json').write_text(json.dumps(record),encoding='utf-8'); self.assertIsNone(s.cleanup_progress('phone',ident,now))
                record['state']='running'; record['extra']='private'; (root/'verified-media-cleanup-phone.json').write_text(json.dumps(record),encoding='utf-8'); self.assertIsNone(s.cleanup_progress('phone',ident,now))
            finally: s.REG.root=old
    def test_benchmark_phase_unknown_or_stale_without_leaking_reason(self):
        import datetime
        now=datetime.datetime(2026,12,2,12,tzinfo=datetime.timezone.utc)
        result=s.benchmark_phase({'status':'running','observed_utc':'2026-12-02T11:57:00Z','reason':'secret'},now)
        self.assertTrue(result['stale']); self.assertNotIn('secret',str(result))
        self.assertEqual(s.benchmark_phase({'status':'invalid','observed_utc':'bad'},now)['state'],'unknown')
    def test_collector_status_uses_observation_not_completion_second(self):
        previous='2026-12-02T10:00:00Z'; observed='2026-12-02T10:01:01Z'
        self.assertEqual(s.collector_status([{'_observed_at':observed}],previous),{'state':'ok','last_success_at':observed})
        self.assertEqual(s.collector_status([{'_observed_at':None}],previous),{'state':'degraded','last_success_at':previous})
    def test_own_chat_lease_keeps_live_model_telemetry(self):
        import contextlib,io,time,unittest.mock
        identity={'serial':'physical','model':'Phone'}
        lease=types.SimpleNamespace(exists=lambda:True,read_text=lambda:'{"actor":"dashboard-chat","token":"secret","uncertain":true,"expires":1}')
        reg=types.SimpleNamespace(root=Path('state'),lease_path=lambda serial:lease)
        old={'_identity_hash':__import__('hashlib').sha256(b'physical').hexdigest(),'_transport_hash':__import__('hashlib').sha256(b'100.64.0.1:35353').hexdigest(),'last_seen_at':'2026-12-02T10:00:00Z','metrics':{k:s.metric() for k in s.METRICS},'_counter':{'count':40,'active':1,'time':time.monotonic()-10}}
        def adb(transport,*args):
            if args==('cat','/proc/stat'): return 'cpu 1 1 1 10 0 0 0 0\n'
            if args==('cat','/proc/meminfo'): return 'MemTotal: 1000 kB\nMemAvailable: 600 kB\n'
            if args==('dumpsys','thermalservice'): return 'Thermal Status: 0\n'
            if args==('dumpsys','battery'): return 'level: 82\n'
            raise ValueError()
        def get(url):
            if url.endswith('/status'): return {'worker':True,'apiReady':True,'coordinator':True}
            return {'model_alias':'/models/test.gguf','is_sleeping':False}
        def open_metrics(*a,**k): return io.BytesIO(b'llamacpp:tokens_predicted_total 50\nllamacpp:requests_processing 1\n')
        with unittest.mock.patch.multiple(s,REG=reg,ACTIVE_CHATS={'physical'},lock=lambda *a,**k:contextlib.nullcontext(),Adb=lambda **k:None,physical_identity=lambda *a:identity,device_addresses=lambda *a:['100.64.0.1'],read_device_ports=lambda *a:dict(s.DEFAULT_PORTS),adb_run=adb,getjson=get,phone_open=open_metrics):
            d,p=s.collect_one(('phone','100.64.0.1:35353',identity),old,True)
        self.assertEqual(d['state'],'online'); self.assertEqual(d['reservation']['owner'],'dashboard-chat')
        self.assertEqual(d['metrics']['loaded_model']['value'],'test.gguf'); self.assertGreater(d['metrics']['live_tokens_per_second']['value'],0)
        self.assertNotIn('secret',str(d)); self.assertTrue(p['eligible'])
    def test_managed_starting_to_active_refreshes_without_waiting(self):
        import contextlib,hashlib,io,time,unittest.mock
        identity={'serial':'physical','model':'Phone'}; transport='100.64.0.1:35353'; actor='dashboard-cluster-owned'; ports=dict(s.DEFAULT_PORTS)
        lease_data={'actor':actor,'token':'secret','uncertain':True,'reason':'cluster_runtime_ownership','expires':1}
        lease=types.SimpleNamespace(exists=lambda:True,read_text=lambda:json.dumps(lease_data))
        def require(serial,a,token):
            if (serial,a,token)!=('physical',actor,'secret'): raise ValueError('bad lease')
        reg=types.SimpleNamespace(root=Path('state'),lease_path=lambda serial:lease,require_lease=require)
        control=types.SimpleNamespace(data={'state':'starting','actor':actor,'ids':['phone'],'lease_hashes':{'phone':hashlib.sha256(b'secret').hexdigest()},'bindings':{'phone':{'serial':'physical','model':'Phone','transport':transport,'ports':ports}}})
        metrics={k:s.metric() for k in s.METRICS}; metrics['loaded_model']=s.metric('test.gguf','llm:/props','old')
        old={'_identity_hash':hashlib.sha256(b'physical').hexdigest(),'_transport_hash':hashlib.sha256(transport.encode()).hexdigest(),'_verified_at':time.time(),'_ports':ports,'_addresses':['100.64.0.1'],'last_seen_at':'old','metrics':metrics}
        def adb(t,*args):
            if args==('cat','/proc/stat'): return 'cpu 1 1 1 10 0 0 0 0\n'
            if args==('cat','/proc/meminfo'): return 'MemTotal: 1000 kB\nMemAvailable: 600 kB\n'
            if args==('dumpsys','thermalservice'): return 'Thermal Status: 0\n'
            if args==('dumpsys','battery'): return 'level: 82\n'
            raise ValueError()
        def get(url):
            if url.endswith('/status'): return {'worker':True,'apiReady':True,'coordinator':True}
            return {'model_alias':'/models/test.gguf','is_sleeping':False}
        kwargs=dict(REG=reg,CONTROL=control,lock=lambda *a,**k:contextlib.nullcontext(),Adb=lambda **k:None,physical_identity=lambda *a:identity,device_addresses=lambda *a:['100.64.0.1'],read_device_ports=lambda *a:ports,adb_run=adb,getjson=get,phone_open=lambda *a,**k:io.BytesIO(b'llamacpp:tokens_predicted_total 50\nllamacpp:requests_processing 0\n'),coordinator_command=lambda *a:['binary','-m','/models/test.gguf'],coordinator_generation_identity=lambda *a:{'pid':7,'start_ticks':1,'boot_id':'00000000-0000-0000-0000-000000000000','cmd_sha256':'a'*64})
        with unittest.mock.patch.multiple(s,**kwargs):
            paused,_=s.collect_one(('phone',transport,identity),old,False)
            self.assertTrue(paused['_resume_detail']); self.assertTrue(paused['metrics']['loaded_model']['stale']); self.assertEqual(paused['metrics']['loaded_model']['observed_at'],'old')
            control.data['state']='active'
            active,private=s.collect_one(('phone',transport,identity),paused,False)
        self.assertEqual(active['reservation']['state'],'model_reserved'); self.assertEqual(active['state'],'online'); self.assertTrue(private['verified'])
        self.assertEqual(active['metrics']['loaded_model']['value'],'test.gguf'); self.assertFalse(active['metrics']['loaded_model']['stale'])
        self.assertNotIn('secret',str(active))
    def test_lock_contention_never_reports_unreserved(self):
        import contextlib,unittest.mock
        @contextlib.contextmanager
        def busy(*a,**k): raise TimeoutError(); yield
        identity={'serial':'physical','model':'Phone'}
        reg=types.SimpleNamespace(root=Path('state'))
        with unittest.mock.patch.multiple(s,REG=reg,lock=busy):
            d,p=s.collect_one(('phone','100.64.0.1:35353',identity),None,False)
        self.assertEqual(d['reservation']['state'],'unknown'); self.assertEqual(d['connectivity']['adb'],'suspended')
    def test_lock_contention_reads_only_active_preservation_lease_for_passive_status(self):
        import contextlib,hashlib,tempfile,time,unittest.mock
        @contextlib.contextmanager
        def busy(*a,**k): raise TimeoutError(); yield
        identity={'serial':'physical','model':'Phone'}; transport='100.64.0.1:35353'; ports=dict(s.DEFAULT_PORTS)
        metrics={k:s.metric(1,'old','old',stale=True) for k in s.METRICS}
        old={'_identity_hash':hashlib.sha256(b'physical').hexdigest(),'_transport_hash':hashlib.sha256(transport.encode()).hexdigest(),'_ports':ports,'metrics':metrics}
        with tempfile.TemporaryDirectory() as directory:
            lease_path=Path(directory)/'lease.json'; lease_path.write_text(json.dumps({'actor':'phone-preservation','expires':time.time()+30}),encoding='utf8')
            reg=types.SimpleNamespace(root=Path(directory),lease_path=lambda serial:lease_path)
            status=lambda url:{'apiPort':ports['api'],'ram':1000,'free':600,'battery':82,'tempC':31.5}
            with unittest.mock.patch.multiple(s,REG=reg,lock=busy,getjson=status): d,p=s.collect_one(('phone',transport,identity),old,False)
        self.assertEqual((d['reservation']['state'],d['connectivity']['adb'],d['connectivity']['distai']),('busy','suspended','online'))
        self.assertFalse(p['eligible']); self.assertEqual(s.excluded_devices([d],{'phone':p},[]),[{'device_id':'phone','reason':'suspended'}])
        self.assertFalse(d['metrics']['battery_percent']['stale']); self.assertFalse(d['metrics']['memory_available_bytes']['stale']); self.assertTrue(d['metrics']['thermal_status']['stale'])
    def test_preservation_lease_uses_only_bound_passive_status_and_stays_excluded(self):
        import contextlib,hashlib,time,unittest.mock
        identity={'serial':'physical','model':'Phone'}; transport='100.64.0.1:35353'; ports=dict(s.DEFAULT_PORTS)
        lease_data={'actor':'phone-preservation','uncertain':False,'expires':time.time()+300}
        lease=types.SimpleNamespace(exists=lambda:True,read_text=lambda:json.dumps(lease_data))
        reg=types.SimpleNamespace(root=Path('state'),lease_path=lambda serial:lease)
        metrics={k:s.metric(1,'old','old',stale=True) for k in s.METRICS}
        old={'_identity_hash':hashlib.sha256(b'physical').hexdigest(),'_transport_hash':hashlib.sha256(transport.encode()).hexdigest(),'_ports':ports,'_verified_at':time.time()-1000,'last_seen_at':'old','metrics':metrics}
        seen=[]
        def get(url):
            seen.append(url); return {'dev':'Google Pixel9Pro','ram':15583,'free':4537,'battery':80,'charging':True,'tempC':24.8,'worker':True,'coordinator':False,'apiPort':ports['api'],'apiReady':False,'workerClients':0,'workerMb':5,'workerCpu':0,'tokS':0.0,'bench':{}}
        with unittest.mock.patch.multiple(s,REG=reg,lock=lambda *a,**k:contextlib.nullcontext(),getjson=get,Adb=unittest.mock.Mock()):
            d,p=s.collect_one(('phone',transport,identity),old,False)
        self.assertEqual(len(seen),1); self.assertTrue(seen[0].endswith('/status'))
        self.assertEqual((d['state'],d['connectivity']['adb'],d['connectivity']['distai']),('unknown','suspended','online'))
        self.assertFalse(p['verified']); self.assertFalse(p['eligible']); self.assertEqual(s.excluded_devices([d],{'phone':p},[]) ,[{'device_id':'phone','reason':'suspended'}])
        self.assertEqual(d['metrics']['memory_total_bytes']['value'],15583*1048576); self.assertEqual(d['metrics']['memory_available_bytes']['value'],4537*1048576)
        self.assertFalse(d['metrics']['temperature_c']['stale']); self.assertFalse(d['metrics']['battery_percent']['stale'])
        self.assertTrue(d['metrics']['cpu_percent']['stale']); self.assertTrue(d['metrics']['thermal_status']['stale']); self.assertTrue(d['metrics']['memory_used_bytes']['stale'])
    def test_passive_preservation_status_requires_port_echo_and_actor(self):
        import contextlib,hashlib,time,unittest.mock
        identity={'serial':'physical','model':'Phone'}; transport='100.64.0.1:35353'; ports=dict(s.DEFAULT_PORTS)
        lease_data={'actor':'phone-preservation','uncertain':False,'expires':time.time()+300}
        lease=types.SimpleNamespace(exists=lambda:True,read_text=lambda:json.dumps(lease_data))
        reg=types.SimpleNamespace(root=Path('state'),lease_path=lambda serial:lease)
        old={'_identity_hash':hashlib.sha256(b'physical').hexdigest(),'_transport_hash':hashlib.sha256(transport.encode()).hexdigest(),'_ports':ports,'metrics':{k:s.metric(1,'old','old',stale=True) for k in s.METRICS}}
        modern_good=lambda url:{'rpcPort':ports['rpc'],'statusPort':ports['status'],'apiPort':ports['api'],'benchPort':ports['bench'],'ram':1000,'free':600,'battery':82,'tempC':31.5}
        with unittest.mock.patch.object(s,'getjson',modern_good): self.assertIsNotNone(s.passive_preservation_status('100.64.0.1',old))
        bad=lambda url:{'rpcPort':ports['rpc']+1,'statusPort':ports['status'],'apiPort':ports['api'],'benchPort':ports['bench'],'ram':1000,'free':600,'battery':82,'tempC':31.5}
        with unittest.mock.patch.multiple(s,REG=reg,lock=lambda *a,**k:contextlib.nullcontext(),getjson=bad): d,_=s.collect_one(('phone',transport,identity),old,False)
        self.assertEqual(d['connectivity']['distai'],'suspended'); self.assertTrue(d['metrics']['battery_percent']['stale'])
        partial=lambda url:{'rpcPort':ports['rpc'],'apiPort':ports['api'],'ram':1000,'free':600,'battery':82,'tempC':31.5}
        with unittest.mock.patch.multiple(s,REG=reg,lock=lambda *a,**k:contextlib.nullcontext(),getjson=partial): d,_=s.collect_one(('phone',transport,identity),old,False)
        self.assertEqual(d['connectivity']['distai'],'suspended'); self.assertTrue(d['metrics']['battery_percent']['stale'])
        lease_data['actor']='someone-else'
        called=[]
        with unittest.mock.patch.multiple(s,REG=reg,lock=lambda *a,**k:contextlib.nullcontext(),getjson=lambda url:called.append(url) or {}): d,_=s.collect_one(('phone',transport,identity),old,False)
        self.assertEqual(called,[]); self.assertEqual(d['connectivity']['distai'],'suspended')
    def test_foreign_or_mismatched_managed_lease_stays_suspended(self):
        import contextlib,hashlib,unittest.mock
        identity={'serial':'physical','model':'Phone'}; transport='100.64.0.1:35353'; actor='dashboard-cluster-owned'; ports=dict(s.DEFAULT_PORTS)
        lease=types.SimpleNamespace(exists=lambda:True,read_text=lambda:json.dumps({'actor':actor,'token':'bad','uncertain':True,'reason':'cluster_runtime_ownership','expires':1}))
        reg=types.SimpleNamespace(root=Path('state'),lease_path=lambda serial:lease,require_lease=lambda *a:(_ for _ in ()).throw(ValueError('token mismatch')))
        control=types.SimpleNamespace(data={'state':'active','actor':actor,'ids':['phone'],'lease_hashes':{'phone':hashlib.sha256(b'secret').hexdigest()},'bindings':{'phone':{'serial':'physical','model':'Phone','transport':transport,'ports':ports}}})
        with unittest.mock.patch.multiple(s,REG=reg,CONTROL=control,lock=lambda *a,**k:contextlib.nullcontext()):
            d,p=s.collect_one(('phone',transport,identity),None,False)
        self.assertEqual(d['reservation']['state'],'uncertain'); self.assertEqual(d['connectivity']['adb'],'suspended'); self.assertFalse(p['verified'])
        lease.read_text=lambda:json.dumps({'actor':'someone-else','token':'secret','uncertain':True,'reason':'cluster_runtime_ownership','expires':1})
        with unittest.mock.patch.multiple(s,REG=reg,CONTROL=control,lock=lambda *a,**k:contextlib.nullcontext()):
            d,p=s.collect_one(('phone',transport,identity),None,False)
        self.assertEqual(d['reservation']['state'],'uncertain'); self.assertEqual(d['connectivity']['adb'],'suspended'); self.assertFalse(p['verified'])
    def test_dynamic_adb_port_and_independent_metrics(self):
        import contextlib,subprocess,unittest.mock
        identity={'serial':'physical','model':'Pixel'}
        reg=types.SimpleNamespace(root=Path('state'),lease_path=lambda serial:types.SimpleNamespace(exists=lambda:False))
        def adb(transport,*args):
            if args==('cat','/proc/stat'): raise subprocess.CalledProcessError(1,'adb')
            if args==('cat','/proc/meminfo'): return 'MemTotal: 1000 kB\nMemAvailable: 600 kB\n'
            if args==('dumpsys','thermalservice'): return 'Thermal Status: 1\n'
            if args==('dumpsys','battery'): return '  level: 82\n'
            raise ValueError('unsupported')
        def offline(url): raise OSError('offline')
        with unittest.mock.patch.multiple(s,REG=reg,lock=lambda *a,**k:contextlib.nullcontext(),Adb=lambda **k:None,physical_identity=lambda *a:identity,device_addresses=lambda *a:['192.168.1.9'],read_device_ports=lambda *a:dict(s.DEFAULT_PORTS),adb_run=adb,getjson=offline):
            d,p=s.collect_one(('pixel','192.168.1.9:35353',identity),None,True)
        self.assertEqual(d['state'],'online'); self.assertEqual(d['connectivity']['adb'],'online'); self.assertEqual(d['connectivity']['distai'],'offline')
        self.assertEqual(d['metrics']['memory_available_bytes']['value'],600*1024)
        self.assertEqual(d['metrics']['battery_percent']['value'],82); self.assertEqual(d['metrics']['thermal_status']['value'],1)
        self.assertIsNone(d['metrics']['cpu_percent']['value'])
    def test_process_rss_uses_verified_pid_kernel_vmrss(self):
        import unittest.mock
        calls=[]; status=['Name:\trpc\nVmRSS:\t    2828 kB\n']
        def adb(transport,*args):
            calls.append(args)
            if args==('run-as','com.distai.app','ps','-A','-o','PID,NAME'): return ' 123 librpcserver_v7.so\n'
            if args[-1]=='/proc/123/cmdline': return '/data/app/lib/librpcserver_v7.so\0'
            if args[-1]=='/proc/123/status': return status[0]
            raise AssertionError(args)
        with unittest.mock.patch.object(s,'adb_run',side_effect=adb):
            self.assertEqual(s.process_rss('t','rpcserver'),2828*1024)
            for bad in ('Name: rpc\n','VmRSS: 0 kB\n','VmRSS: -1 kB\n','VmRSS: 10 MB\n','VmRSS: 5 kB\nVmRSS: bad\n','VmRSS: 8796093022209 kB\n'):
                status[0]=bad
                with self.assertRaises(ValueError): s.process_rss('t','rpcserver')
        self.assertFalse(any('getconf' in cmd for cmd in calls))

    def test_pool_uses_available_not_total(self):
        total=[s.metric(8000,'test','t')]; available=[s.metric(5000,'test','t')]
        self.assertEqual(s.pool_memory(total,available,1000),(8000,5000,4000,7000))
        available[0]['stale']=True
        self.assertEqual(s.pool_memory(total,available,1000),(8000,None,None,7000))
    def test_cluster_declared_rpc_is_not_confirmed_sharding(self):
        metrics={k:s.metric() for k in s.METRICS}
        metrics['loaded_model']=s.metric('test.gguf','llm:/props','2026-12-02T10:00:00Z')
        metrics['live_tokens_per_second']=s.metric(12,'llm:/metrics','2026-12-02T10:00:00Z')
        head={'id':'head','state':'online','metrics':metrics,'_rpc':['192.168.1.9:50052'],'_rpc_at':'2026-12-02T10:00:00Z'}
        private={'head':{'verified':True,'addresses':['192.168.1.8']},'worker':{'verified':True,'addresses':['192.168.1.9'],'ports':dict(s.DEFAULT_PORTS)}}
        cluster=s.cluster_snapshot([head],private,{'usable_bytes':4000})
        self.assertEqual(cluster['state'],'unknown'); self.assertEqual(cluster['model']['name'],'test.gguf')
        self.assertEqual(cluster['assignments'][1]['observed'],'configured'); self.assertIsNone(cluster['assignments'][1]['planned_layers'])
        self.assertEqual(cluster['fit']['status'],'unknown'); self.assertEqual(cluster['fit']['available_budget_bytes'],4000)
        self.assertEqual(cluster['live_tokens_per_second']['value'],12)
        head['_rpc']=['192.168.1.10:50052']; self.assertEqual(s.cluster_snapshot([head],private,{})['evidence']['detail'],'rpc_membership_unresolved')
        head['_rpc']=[]; self.assertEqual(s.cluster_snapshot([head],private,{})['state'],'unknown')
    def test_fresh_single_device_runtime_is_active_without_worker_proof(self):
        import copy
        metrics={k:s.metric() for k in s.METRICS}; metrics['loaded_model']=s.metric('m.gguf','llm:/props','t')
        head={'id':'head','state':'online','metrics':metrics,'_rpc':[],'_rpc_at':'t','_generation_fresh':True}
        private={'head':{'verified':True}}
        result=s.cluster_snapshot([head],private,{})
        self.assertEqual(result['state'],'active'); self.assertEqual(result['evidence']['detail'],'single_device_runtime_confirmed')
        self.assertEqual(len(result['assignments']),1); self.assertEqual(result['assignments'][0]['role'],'coordinator'); self.assertIsNone(result['assignments'][0]['observed_layers'])
        stale=copy.deepcopy(head); stale['_generation_fresh']=False
        self.assertEqual(s.cluster_snapshot([stale],private,{})['state'],'unknown')
        missing=copy.deepcopy(head); missing['metrics']['loaded_model']=s.metric()
        self.assertEqual(s.cluster_snapshot([missing],private,{})['state'],'unknown')
        second=copy.deepcopy(head); second['id']='other'; private['other']={'verified':True}
        self.assertEqual(s.cluster_snapshot([head,second],private,{})['state'],'unknown')

    def test_runtime_role_and_assigned_model_from_confirmed_cluster(self):
        head={'id':'head','_status_info':{'worker_ready':True,'coordinator':True,'observed_at':'t'},'_processing':{'value':1,'observed_at':'t'}}
        worker={'id':'worker','_status_info':{'worker_ready':True,'coordinator':False,'observed_at':'t'}}
        other={'id':'other','_status_info':{'worker_ready':True,'coordinator':False,'observed_at':'t'}}
        cluster={'coordinator_device_id':'head','model':{'name':'m.gguf'},'assignments':[{'device_id':'head','role':'coordinator','observed':'confirmed'},{'device_id':'worker','role':'worker','observed':'confirmed'},{'device_id':'other','role':'worker','observed':'configured'}]}
        s.attach_runtime([head,worker,other],cluster)
        self.assertEqual(worker['runtime']['assigned_model'],'m.gguf'); self.assertEqual(worker['runtime']['inference_state'],'busy')
        self.assertIsNone(other['runtime']['assigned_model']); self.assertEqual(other['runtime']['inference_state'],'unknown')
    def test_catalog_profile_is_not_runtime_hash_proof(self):
        import unittest.mock
        metrics={k:s.metric() for k in s.METRICS}; metrics['loaded_model']=s.metric('m.gguf','llm:/props','t')
        head={'id':'head','state':'online','metrics':metrics,'_rpc':[],'_rpc_at':'t'}
        profile={'id':'m.gguf','size_bytes':123,'sha256':'a'*64,'layers':30}
        with unittest.mock.patch.object(s,'PROFILE_CACHE',{'m.gguf':profile}): cluster=s.cluster_snapshot([head],{'head':{'verified':True}}, {})
        self.assertEqual(cluster['model_profile']['verification'],'catalog_only'); self.assertIsNone(cluster['model']['sha256']); self.assertEqual(cluster['fit']['status'],'unknown')
    def test_rebound_identity_and_transport_never_reuse_previous_observations(self):
        import hashlib
        h=lambda v:hashlib.sha256(v.encode()).hexdigest()
        old={'_identity_hash':h('old'),'_transport_hash':h('8.8.8.8:1'),'_verified_at':9999999999,'_ports':dict(s.DEFAULT_PORTS),'_addresses':['8.8.8.8'],'last_seen_at':'old','display_name':'Old', '_display_identity':h('old'),'metrics':{'battery_percent':s.metric(55,'test','old')}}
        changed,_=s.collect_one(('slot','8.8.8.8:1',{'serial':'new','model':'new'}),old,False)
        self.assertIsNone(changed['metrics']['battery_percent']['value']); self.assertIsNone(changed['last_seen_at']); self.assertEqual(changed['display_name'],'slot')
        moved,_=s.collect_one(('slot','8.8.8.8:2',{'serial':'old','model':'old'}),old,False)
        self.assertIsNone(moved['metrics']['battery_percent']['value']); self.assertIsNone(moved['last_seen_at'])
    def test_released_maintenance_resume_forces_detail_probe_but_busy_stays_suspended(self):
        import contextlib,hashlib,unittest.mock
        identity={'serial':'physical','model':'Phone'}; transport='100.64.0.1:35353'
        old={'_identity_hash':hashlib.sha256(b'physical').hexdigest(),'_transport_hash':hashlib.sha256(transport.encode()).hexdigest(),'_resume_detail':True,'metrics':{'battery_percent':s.metric(55,'old','old')}}
        lease=types.SimpleNamespace(exists=lambda:False)
        reg=types.SimpleNamespace(root=Path('state'),lease_path=lambda serial:lease)
        calls=[]
        with unittest.mock.patch.multiple(s,REG=reg,lock=lambda *a,**k:contextlib.nullcontext(),Adb=lambda **k:None,physical_identity=lambda *a:calls.append('physical') or identity,read_device_ports=lambda *a:None,device_addresses=lambda *a:[],safe_adb_run=lambda *a:None):
            d,p=s.collect_one(('phone',transport,identity),old,False)
        self.assertEqual(calls,['physical']); self.assertTrue(p['verified']); self.assertTrue(d['metrics']['battery_percent']['stale'])
    def test_basic_tick_refreshes_legacy_guard_without_framework_thermal(self):
        import contextlib,hashlib,time,unittest.mock
        identity={'serial':'physical','model':'Legacy'}; transport='100.64.0.1:35353'; ports=dict(s.DEFAULT_PORTS)
        metrics={key:s.metric() for key in s.METRICS}; old={'_identity_hash':hashlib.sha256(b'physical').hexdigest(),'_transport_hash':hashlib.sha256(transport.encode()).hexdigest(),'_verified_at':time.time(),'_ports':ports,'_addresses':['100.64.0.1'],'connectivity':{'adb':'online','distai':'online','llm':'offline'},'metrics':metrics}
        reg=types.SimpleNamespace(root=Path('state'),lease_path=lambda serial:types.SimpleNamespace(exists=lambda:False))
        hardware='CPU temperatures: [26.7]\nCPU throttling temperatures: [85.0]\nCPU shutdown temperatures: [117.0]\nBattery temperatures: [25.0]\nBattery throttling temperatures: [50.0]\nBattery shutdown temperatures: [60.0]\nSkin temperatures: [25.0]\nSkin throttling temperatures: [50.0]\nSkin shutdown temperatures: [90.0]\n'
        def read(_,*args):
            if args==('getprop','ro.build.version.sdk'): return '28'
            if args==('dumpsys','hardware_properties'): return hardware
            return None
        with unittest.mock.patch.multiple(s,REG=reg,lock=lambda *a,**k:contextlib.nullcontext(),safe_adb_run=read,getjson=lambda url:{'worker':True,'coordinator':False},physical_identity=lambda *a:self.fail('basic tick must not detail-probe')):
            d,p=s.collect_one(('legacy',transport,identity),old,False)
        self.assertTrue(p['eligible']); self.assertTrue(p['legacy_worker_only']); self.assertIsNone(d['metrics']['thermal_status']['value'])
    def test_modern_sdk_null_framework_thermal_does_not_probe_hardware(self):
        import unittest.mock
        calls=[]
        def read(_,*args):
            calls.append(args)
            if args==('getprop','ro.build.version.sdk'): return '35'
            self.fail('modern SDK must not read hardware_properties')
        with unittest.mock.patch.object(s,'safe_adb_run',read):
            guard=s.legacy_worker_guard('transport','2026-12-04T00:00:00Z')
        self.assertFalse(guard.admission_allowed); self.assertEqual(guard.reason,'api_not_legacy')
        self.assertEqual(calls,[('getprop','ro.build.version.sdk')])
    def test_history_cleared_on_identity_change_and_slot_removal(self):
        s.HISTORY.clear(); s.HISTORY_BINDINGS.clear()
        s.reconcile_history([{'id':'phone','_identity_hash':'old'}]); s.HISTORY[('phone','battery_percent')].append((0,'t',55))
        s.reconcile_history([{'id':'phone','_identity_hash':'new'}]); self.assertNotIn(('phone','battery_percent'),s.HISTORY)
        s.HISTORY[('phone','battery_percent')].append((0,'t',60)); s.reconcile_history([])
        self.assertNotIn(('phone','battery_percent'),s.HISTORY); self.assertNotIn('phone',s.HISTORY_BINDINGS)
    def test_verified_names_and_identity_rebind(self):
        import unittest.mock,hashlib
        with unittest.mock.patch.object(s,'safe_adb_run',lambda transport,*args:'REDMAGIC 6' if args[0]=='settings' else None):
            self.assertEqual(s.display_device_name('t',{'model':'NX669J'}),'REDMAGIC 6')
        with unittest.mock.patch.object(s,'safe_adb_run',lambda *args:None):
            self.assertEqual(s.display_device_name('t',{'model':'SM-M135F'}),'Galaxy M13')
        self.assertIsNone(s.safe_device_name('name\ncontrol'))
        old={'display_name':'Old device','_display_identity':hashlib.sha256(b'old').hexdigest(),'last_seen_at':None,'metrics':{}}
        d,_=s.collect_one(('slot',None,{'serial':'new','model':'new'}),old,False)
        self.assertEqual(d['display_name'],'slot')
    def test_rate_persists_but_runtime_change_is_stale(self):
        import tempfile,hashlib
        serial='physical'; endpoints=['192.168.1.2:50052']
        item={'rate':9.4,'model':'test.gguf','at':s.now(),'identity_hash':hashlib.sha256(serial.encode()).hexdigest(),'topology_hash':s.topology_digest(endpoints),'generation_hash':'a'*64}
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'rates.json'; s.save_last_rates({'phone':item},path); loaded=s.load_last_rates(path)
            self.assertEqual(loaded,{'phone':item})
            self.assertNotIn('prompt',path.read_text())
        def device(rpc): return {'_rpc':rpc,'_generation_fresh':True,'_generation_hash':'a'*64,'metrics':{'last_request_tokens_per_second':s.metric()}}
        same=device(endpoints); s.attach_last_rate(same,{'model':'/models/test.gguf'},loaded['phone'],serial)
        self.assertEqual(same['metrics']['last_request_tokens_per_second']['value'],9.4); self.assertFalse(same['metrics']['last_request_tokens_per_second']['stale'])
        changed=device(['192.168.1.3:50052']); s.attach_last_rate(changed,{'model':'/models/test.gguf'},loaded['phone'],serial)
        self.assertTrue(changed['metrics']['last_request_tokens_per_second']['stale']); self.assertEqual(changed['last_request']['model'],'test.gguf')
        cached=device(endpoints); cached['_generation_fresh']=False
        s.attach_last_rate(cached,{'model':'/models/test.gguf'},loaded['phone'],serial)
        self.assertTrue(cached['metrics']['last_request_tokens_per_second']['stale']); self.assertFalse(cached['last_request']['current_runtime'])
        restarted=device(endpoints); restarted['_generation_hash']='b'*64
        s.attach_last_rate(restarted,{'model':'/models/test.gguf'},loaded['phone'],serial)
        self.assertTrue(restarted['metrics']['last_request_tokens_per_second']['stale']); self.assertTrue(restarted['last_request']['current_topology']); self.assertFalse(restarted['last_request']['current_runtime'])
        unverified=device(None); s.attach_last_rate(unverified,{'model':None},loaded['phone'],serial)
        self.assertTrue(unverified['metrics']['last_request_tokens_per_second']['stale'])
        other=device(endpoints); s.attach_last_rate(other,{'model':'/models/test.gguf'},loaded['phone'],'different')
        self.assertIsNone(other['metrics']['last_request_tokens_per_second']['value'])
    def test_preservation_running_and_last_receipt_separate(self):
        import datetime,hashlib
        now=datetime.datetime(2026,12,2,12,tzinfo=datetime.timezone.utc); identity={'serial':'physical'}; h=hashlib.sha256(b'physical').hexdigest()
        receipt={'identity_sha256':h,'checked_at':'2026-12-02T10:00:00Z','status':'shared_storage_complete','shared_storage_complete':True,'copied':1,'verified_existing':9}
        attempt={'identity_sha256':h,'state':'copying','updated_at':'2026-12-02T11:59:50Z','started_at':'2026-12-02T11:59:00Z','current_file_total_bytes':100,'current_file_copied_bytes':20,'unique_verified_paths':5,'verified_archive_bytes':999,'path':'SECRET'}
        result=s.preservation_record({'phone':{'attempt':attempt,'last_verified':receipt}},'phone',identity,now)
        self.assertEqual(result['state'],'unknown'); self.assertEqual(result['attempt']['state'],'copying'); self.assertFalse(result['attempt']['stale'])
        self.assertTrue(result['last_verified']['stale']); self.assertEqual(result['last_verified']['updated_at'],receipt['checked_at']); self.assertNotIn('SECRET',str(result))
        attempt['updated_at']='2026-12-02T11:58:00Z'; self.assertTrue(s.preservation_record({'phone':{'attempt':attempt,'last_verified':receipt}},'phone',identity,now)['attempt']['stale'])
        self.assertIsNone(s.preservation_record({'phone':{'attempt':attempt,'last_verified':receipt}},'phone',{'serial':'different'},now))
    def test_destination_rollup_preserves_newer_media_and_unknown_archive_pending(self):
        import datetime,hashlib
        now=datetime.datetime(2026,12,2,12,tzinfo=datetime.timezone.utc); identity={'serial':'physical'}; h=hashlib.sha256(b'physical').hexdigest()
        base={'media_count':10,'media_observed_at':'2026-12-02T11:59:30Z'}
        record={'identity_sha256':h,'checked_at':'2026-12-02T11:59:00Z','media':{'verified':4,'pending':2,'excluded_by_user':5,'scope':'archived_media_versions'},'archive':{'verified':2,'pending':None,'scope':'historical_verified_chat_sources'}}
        result=s.join_destinations(base,record,identity,now)
        self.assertEqual(result['media_count'],10); self.assertEqual(result['archive_count'],2); self.assertIsNone(result['archive_pending']); self.assertEqual(result['archive_status'],'historical_verified')
        self.assertIsNone(s.join_destinations(None,record,{'serial':'different'},now))
        record['checked_at']='2026-12-02T11:59:40Z'; self.assertEqual(s.join_destinations(base,record,identity,now)['media_count'],4); self.assertEqual(s.join_destinations(base,record,identity,now)['media_excluded_by_user'],5)
    def test_ingest_summary_identity_scope_counts_and_stale(self):
        import datetime,hashlib
        now=datetime.datetime(2026,12,2,12,tzinfo=datetime.timezone.utc); identity={'serial':'physical'}; h=hashlib.sha256(b'physical').hexdigest()
        record={'identity_sha256':h,'updated_at':'2026-12-02T11:59:00Z','verified':3,'historical_verified':704,'pending':0,'examined':3,'new_verified':3,'duplicate_verified':0,'scope':'media_only','path':'SECRET','owner_id':'SECRET'}
        result=s.join_ingest(None,record,identity,now)
        self.assertEqual(result['media_count'],707); self.assertEqual(result['media_status'],'verified_subset'); self.assertEqual(result['media_scope'],'media_only'); self.assertIsNone(result['media_verified_bytes']); self.assertIsNone(result['archive_count']); self.assertNotIn('SECRET',str(result)); self.assertNotIn(h,str(result))
        self.assertIsNone(s.join_ingest(None,record,{'serial':'different'},now))
        for bad in [dict(record,scope='all_eligible'),dict(record,pending=-1),dict(record,verified=True),dict(record,verified=4),dict(record,updated_at='bad')]: self.assertIsNone(s.join_ingest(None,bad,identity,now))
        self.assertTrue(s.join_ingest(None,dict(record,updated_at='2026-12-02T10:00:00Z'),identity,now)['media_stale'])
        self.assertEqual(s.join_ingest(None,dict(record,pending=2),identity,now)['media_status'],'partial')
    def test_names_survive_restart_only_for_same_identity(self):
        import hashlib,tempfile,unittest.mock
        identity={'serial':'physical','model':'M2103K19PG'}; h=hashlib.sha256(b'physical').hexdigest()
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'names.json'
            with unittest.mock.patch.object(s,'NAME_CACHE',{}): s.save_observed_name(h,'POCO M3 Pro 5G',s.now(),path)
            restored=s.load_names(path); self.assertEqual(restored[h]['name'],'POCO M3 Pro 5G')
            with unittest.mock.patch.object(s,'NAME_CACHE',restored):
                d,_=s.collect_one(('phone','8.8.8.8:1',identity),None,False)
                other,_=s.collect_one(('phone','8.8.8.8:1',{'serial':'different','model':'M2103K19PG'}),None,False)
            self.assertEqual(d['display_name'],'POCO M3 Pro 5G'); self.assertEqual(other['display_name'],'phone')
    def test_specific_name_survives_generic_later_probe(self):
        import hashlib,contextlib,unittest.mock
        identity={'serial':'physical','model':'M2103K19PG'}; h=hashlib.sha256(b'physical').hexdigest(); transport='100.64.0.1:1234'
        reg=types.SimpleNamespace(root=Path('state'),lease_path=lambda serial:types.SimpleNamespace(exists=lambda:False))
        cache={h:{'name':'POCO M3 Pro 5G','observed_at':s.now()}}
        with unittest.mock.patch.multiple(s,REG=reg,NAME_CACHE=cache,lock=lambda *a,**k:contextlib.nullcontext(),Adb=lambda **k:None,physical_identity=lambda *a:identity,display_device_name=lambda *a:'M2103K19PG',read_device_ports=lambda *a:None,device_addresses=lambda *a:[],safe_adb_run=lambda *a:None):
            d,_=s.collect_one(('phone',transport,identity),None,True)
        self.assertEqual(d['display_name'],'POCO M3 Pro 5G'); self.assertEqual(cache[h]['name'],'POCO M3 Pro 5G')
    def test_model_code_prefers_market_name_and_transport_name_cache(self):
        import hashlib,unittest.mock
        def read(transport,*args):
            if args[0]=='settings': return 'M2103K19PG'
            if args==('getprop','ro.product.marketname'): return 'POCO M3 Pro 5G'
            return None
        with unittest.mock.patch.object(s,'safe_adb_run',read): self.assertEqual(s.display_device_name('t',{'model':'M2103K19PG'}),'POCO M3 Pro 5G')
        h=hashlib.sha256(b'physical').hexdigest(); old={'display_name':'POCO M3 Pro 5G','_display_identity':h,'_identity_hash':h,'_transport_hash':hashlib.sha256(b'8.8.8.8:1').hexdigest(),'metrics':{},'last_seen_at':'old'}
        result,_=s.collect_one(('phone','8.8.8.8:2',{'serial':'physical','model':'M2103K19PG'}),old,False)
        self.assertEqual(result['display_name'],'POCO M3 Pro 5G'); self.assertIsNone(result['last_seen_at'])
    def test_preservation_identity_staleness_and_aggregate(self):
        import datetime,hashlib
        now=datetime.datetime(2026,12,2,12,tzinfo=datetime.timezone.utc)
        ident={'serial':'physical'}; digest=hashlib.sha256(b'physical').hexdigest()
        record={'identity_sha256':digest,'checked_at':'2026-12-02T11:59:00Z','status':'partial','shared_storage_complete':False,'copied':3,'verified_existing':7,'pending':4,'errors':1,'bytes_copied':123,'private_app_data':'not_verified','path':'SECRET_PATH','token':'SECRET_TOKEN'}
        result=s.preservation_record({'phone':record},'phone',ident,now)
        self.assertEqual(result['verified_files'],10); self.assertIsNone(result['verified_bytes']); self.assertIsNone(result['media_status']); self.assertIsNone(result['archive_count'])
        self.assertFalse(result['stale']); self.assertNotIn('SECRET',str(result)); self.assertNotIn(digest,str(result))
        stale=dict(record,checked_at='2026-12-02T10:00:00Z'); self.assertTrue(s.preservation_record({'phone':stale},'phone',ident,now)['stale'])
        self.assertIsNone(s.preservation_record({'phone':record},'phone',{'serial':'different'},now))
        self.assertIsNone(s.preservation_record({'phone':dict(record,checked_at='invalid')},'phone',ident,now))
        self.assertIsNone(s.preservation_record({},'phone',ident,now))
        malformed=dict(record,copied=True,errors=-2); r=s.preservation_record({'phone':malformed},'phone',ident,now)
        self.assertIsNone(r['verified_files']); self.assertIsNone(r['error_count'])
    def test_v2_personal_complete_is_scoped_and_v1_preserved(self):
        import datetime,hashlib
        now=datetime.datetime(2026,12,2,12,tzinfo=datetime.timezone.utc); ident={'serial':'physical'}; h=hashlib.sha256(b'physical').hexdigest()
        record={'identity_sha256':h,'checked_at':'2026-12-02T11:59:00Z','status':'user_files_complete','scope':'user_files_v2','scope_version':2,'user_files_complete':True,'shared_storage_complete':False,'pending':0,'errors':0,'excluded':{'cache_or_temp':48,'installer_package':1}}
        result=s.preservation_record({'phone':record},'phone',ident,now)
        self.assertTrue(result['user_files_complete']); self.assertFalse(result['shared_storage_complete']); self.assertEqual(result['scope_version'],2); self.assertEqual(result['excluded_counts']['installer_package'],1); self.assertTrue(result['last_verified']['user_files_complete'])
        for invalid in (dict(record,scope_version=1),dict(record,scope='shared_storage'),dict(record,shared_storage_complete=True),dict(record,user_files_complete=False)):
            self.assertIsNone(s.preservation_record({'phone':invalid},'phone',ident,now))
        legacy=dict(record,status='shared_storage_complete',scope='shared_storage',shared_storage_complete=True)
        result=s.preservation_record({'phone':legacy},'phone',ident,now); self.assertTrue(result['shared_storage_complete']); self.assertIsNone(result['user_files_complete'])
    def test_accepted_gap_is_sanitized_and_identity_bound(self):
        import datetime,hashlib
        now=datetime.datetime(2026,12,2,12,tzinfo=datetime.timezone.utc); ident={'serial':'physical'}; h=hashlib.sha256(b'physical').hexdigest()
        base={'identity_sha256':h,'checked_at':'2026-12-02T11:59:00Z','status':'user_files_complete','scope':'user_files_v2','scope_version':2,'user_files_complete':True,'shared_storage_complete':False,'pending':0,'errors':0}
        preload=dict(base,accepted_inventory_gap={'version':1,'decision':'user_accepted_unavailable_preload','path':'Preload','reason':'ordinary_adb_permission_denied','physical_identity_sha256':h})
        parsed=s.preservation_record({'phone':preload},'phone',ident,now); self.assertEqual(parsed['accepted_gap'],'preload'); self.assertNotIn(h,str(parsed))
        paths=[hashlib.sha256(str(i).encode()).hexdigest() for i in range(8)]
        protected=dict(base,accepted_file_gap={'version':1,'decision':'user_accepted_unreadable_app_files','reason':'batch_remote_failure','path_sha256':paths,'physical_identity_sha256':h},accepted_pending=8)
        parsed=s.preservation_record({'phone':protected},'phone',ident,now); self.assertEqual((parsed['accepted_gap'],parsed['accepted_pending']),('protected_app_files',8)); self.assertNotIn(paths[0],str(parsed)); self.assertNotIn(h,str(parsed))
        protected['accepted_pending']=7; self.assertIsNone(s.preservation_record({'phone':protected},'phone',ident,now)['accepted_gap'])
        android=dict(base,accepted_inventory_gap={'version':1,'decision':'user_accepted_unavailable_android_app_dirs','paths':['Android/data','Android/obb'],'reason':'ordinary_adb_permission_denied','physical_identity_sha256':h})
        self.assertEqual(s.preservation_record({'phone':android},'phone',ident,now)['accepted_gap'],'android_app_dirs')
        messenger=[hashlib.sha256(('src-'+str(i)).encode()).hexdigest() for i in range(3)]
        source=dict(base,accepted_source_gap={'version':1,'decision':'user_accepted_currently_missing_messenger_source_paths','category':'historically_missing_source','reason':'fresh_complete_inventory_absent_unarchived','count':3,'path_sha256':messenger,'inventory_fingerprint_sha256':hashlib.sha256(b'inventory').hexdigest(),'physical_identity_sha256':h})
        parsed=s.preservation_record({'phone':source},'phone',ident,now); self.assertEqual((parsed['accepted_gap'],parsed['accepted_pending']),('missing_messenger_source',3)); self.assertNotIn(messenger[0],str(parsed)); self.assertNotIn(h,str(parsed))
        source['accepted_source_gap']['count']=4; self.assertIsNone(s.preservation_record({'phone':source},'phone',ident,now)['accepted_gap'])
        generic_ident={'serial':'future','model':'FuturePhone'}; gh=hashlib.sha256(b'future').hexdigest(); physical=hashlib.sha256(b'future\0FuturePhone').hexdigest(); generic_paths=sorted(hashlib.sha256(('future-'+str(i)).encode()).hexdigest() for i in range(2))
        generic=dict(base,identity_sha256=gh,inventory_complete=True,accepted_source_gap={'version':1,'decision':'user_accepted_currently_missing_source_paths','category':'historically_missing_source','reason':'fresh_complete_inventory_absent_unarchived','count':2,'path_sha256':generic_paths,'inventory_fingerprint_sha256':hashlib.sha256(b'fresh').hexdigest(),'physical_identity_sha256':physical})
        parsed=s.preservation_record({'future':generic},'future',generic_ident,now); self.assertEqual((parsed['accepted_gap'],parsed['accepted_pending']),('missing_source',2)); self.assertNotIn(generic_paths[0],str(parsed)); self.assertNotIn(physical,str(parsed))
        generic['inventory_complete']=False; self.assertIsNone(s.preservation_record({'future':generic},'future',generic_ident,now)['accepted_gap'])
    def test_current_source_gaps_project_together_without_private_proof(self):
        import datetime,hashlib
        now=datetime.datetime(2026,12,2,12,tzinfo=datetime.timezone.utc); ident={'serial':'pixel','model':'Pixel 9 Pro'}; h=hashlib.sha256(b'pixel').hexdigest(); physical=hashlib.sha256(b'pixel\0Pixel 9 Pro').hexdigest()
        base={'identity_sha256':h,'checked_at':'2026-12-02T11:59:00Z','status':'user_files_complete','scope':'user_files_v2','scope_version':2,'user_files_complete':True,'shared_storage_complete':False,'pending':0,'errors':0,'inventory_complete':True,'physical_identity_sha256':physical}
        missing=sorted(hashlib.sha256(('missing-'+str(i)).encode()).hexdigest() for i in range(7205)); unreadable=sorted(hashlib.sha256(('unreadable-'+str(i)).encode()).hexdigest() for i in range(7)); reasons=sorted(hashlib.sha256(('unreadable-'+str(i)+'\0PermissionError').encode()).hexdigest() for i in range(7))
        record=dict(base,accepted_source_gap={'version':1,'decision':'user_accepted_currently_missing_source_paths','category':'historically_missing_source','reason':'fresh_complete_inventory_absent_unarchived','count':7205,'path_sha256':missing,'inventory_fingerprint_sha256':hashlib.sha256(b'fresh').hexdigest(),'physical_identity_sha256':physical},accepted_file_gap={'version':1,'decision':'user_accepted_currently_unreadable_source_files','category':'currently_unreadable_source','reason':'fresh_regular_file_direct_eacces','count':7,'path_sha256':unreadable,'pending_reason_sha256':reasons,'inventory_fingerprint_sha256':hashlib.sha256(b'fresh unreadable').hexdigest(),'physical_identity_sha256':physical})
        parsed=s.preservation_record({'pixel':record},'pixel',ident,now)
        self.assertEqual(parsed['accepted_gaps'],[{'kind':'missing_source','count':7205},{'kind':'unreadable_source','count':7}]); self.assertEqual((parsed['accepted_gap'],parsed['accepted_pending']),('missing_source',7205))
        public=str(parsed)
        self.assertNotIn(missing[0],public); self.assertNotIn(unreadable[0],public); self.assertNotIn(reasons[0],public); self.assertNotIn(physical,public)
        record['accepted_file_gap']['pending_reason_sha256']=reasons[:-1]; self.assertEqual(s.preservation_record({'pixel':record},'pixel',ident,now)['accepted_gaps'],[{'kind':'missing_source','count':7205}])
        record['accepted_file_gap']['pending_reason_sha256']=reasons; record['accepted_file_gap']['physical_identity_sha256']='0'*64; self.assertEqual(s.preservation_record({'pixel':record},'pixel',ident,now)['accepted_gaps'],[{'kind':'missing_source','count':7205}])
    def test_retained_archive_source_gap_is_sanitized_identity_bound_and_coexists(self):
        import datetime,hashlib
        now=datetime.datetime(2026,12,2,12,tzinfo=datetime.timezone.utc); ident={'serial':'pixel','model':'Pixel 9 Pro'}; h=hashlib.sha256(b'pixel').hexdigest(); physical=hashlib.sha256(b'pixel\0Pixel 9 Pro').hexdigest()
        base={'identity_sha256':h,'checked_at':'2026-12-02T11:59:00Z','status':'user_files_complete','scope':'user_files_v2','scope_version':2,'user_files_complete':True,'shared_storage_complete':False,'pending':0,'errors':0,'inventory_complete':True,'physical_identity_sha256':physical}
        missing=sorted(hashlib.sha256(('missing-'+str(i)).encode()).hexdigest() for i in range(7266)); unreadable=sorted(hashlib.sha256(('unreadable-'+str(i)).encode()).hexdigest() for i in range(7)); reasons=sorted(hashlib.sha256(('unreadable-'+str(i)+'\0PermissionError').encode()).hexdigest() for i in range(7)); retained=sorted(hashlib.sha256(('retained-'+str(i)).encode()).hexdigest() for i in range(28)); archives=[hashlib.sha256(('archive-'+str(i)).encode()).hexdigest() for i in range(28)]
        record=dict(base,accepted_source_gap={'version':1,'decision':'user_accepted_currently_missing_source_paths','category':'historically_missing_source','reason':'fresh_complete_inventory_absent_unarchived','count':7266,'path_sha256':missing,'inventory_fingerprint_sha256':hashlib.sha256(b'missing').hexdigest(),'physical_identity_sha256':physical},accepted_file_gap={'version':1,'decision':'user_accepted_currently_unreadable_source_files','category':'currently_unreadable_source','reason':'fresh_regular_file_direct_eacces','count':7,'path_sha256':unreadable,'pending_reason_sha256':reasons,'inventory_fingerprint_sha256':hashlib.sha256(b'unreadable').hexdigest(),'physical_identity_sha256':physical},accepted_retained_source_gap={'version':1,'decision':'user_accepted_retained_archive_source_disappeared','category':'historically_archived_source_disappeared','reason':'latest_snapshot_unverified','count':28,'path_sha256':retained,'previous_archive_sha256':archives,'inventory_fingerprint_sha256':hashlib.sha256(b'retained').hexdigest(),'physical_identity_sha256':physical})
        parsed=s.preservation_record({'pixel':record},'pixel',ident,now); self.assertEqual(parsed['accepted_gaps'],[{'kind':'missing_source','count':7266},{'kind':'unreadable_source','count':7},{'kind':'retained_archive_source','count':28}]); public=str(parsed); self.assertNotIn(retained[0],public); self.assertNotIn(archives[0],public); self.assertNotIn(physical,public)
        record['accepted_retained_source_gap']['physical_identity_sha256']='0'*64; self.assertEqual(s.preservation_record({'pixel':record},'pixel',ident,now)['accepted_gaps'],[{'kind':'missing_source','count':7266},{'kind':'unreadable_source','count':7}])
        record['accepted_retained_source_gap']['physical_identity_sha256']=physical; record['accepted_retained_source_gap']['reason']='unknown'; self.assertEqual(s.preservation_record({'pixel':record},'pixel',ident,now)['accepted_gaps'],[{'kind':'missing_source','count':7266},{'kind':'unreadable_source','count':7}])
    def test_residual_inventory_gap_requires_exact_contract_and_is_not_whole_device(self):
        import datetime,hashlib
        now=datetime.datetime(2026,12,2,12,tzinfo=datetime.timezone.utc); ident={'serial':'physical'}; h=hashlib.sha256(b'physical').hexdigest()
        base={'identity_sha256':h,'checked_at':'2026-12-02T11:59:00Z','status':'user_files_complete','scope':'user_files_v2','scope_version':2,'user_files_complete':True,'shared_storage_complete':False,'pending':0,'errors':0}
        gap={'version':1,'decision':'user_accepted_unavailable_preload','path':'Preload','reason':'ordinary_adb_permission_denied','physical_identity_sha256':h,'residual_unknown_scope':True,'reachable_paths_retained':True}
        record=dict(base,inventory_complete=False,scope_complete=True,whole_device_complete=False,accepted_inventory_gap=gap)
        parsed=s.preservation_record({'phone':record},'phone',ident,now); self.assertEqual(parsed['accepted_gaps'],[{'kind':'preload'}]); self.assertNotIn('Preload',str(parsed))
        for bad in (dict(record,whole_device_complete=True),dict(record,inventory_complete=True),dict(record,accepted_inventory_gap=dict(gap,reachable_paths_retained=False)),dict(record,accepted_inventory_gap=dict(gap,extra=True))): self.assertEqual(s.preservation_record({'phone':bad},'phone',ident,now)['accepted_gaps'],[])
        legacy=dict(base,inventory_complete=True,accepted_inventory_gap={k:v for k,v in gap.items() if k not in ('residual_unknown_scope','reachable_paths_retained')})
        self.assertEqual(s.preservation_record({'phone':legacy},'phone',ident,now)['accepted_gaps'],[{'kind':'preload'}])
    def test_missing_corrupt_and_oversize_preservation(self):
        import unittest.mock
        with unittest.mock.patch.object(Path,'open',side_effect=FileNotFoundError): self.assertEqual(s.read_preservation(),{})
        with unittest.mock.patch.object(Path,'open',unittest.mock.mock_open(read_data=b'{broken')): self.assertEqual(s.read_preservation(),{})
        with unittest.mock.patch.object(Path,'open',unittest.mock.mock_open(read_data=b'x'*1048577)): self.assertEqual(s.read_preservation(),{})
    def test_worker_generation_freshness_and_multiclient(self):
        import time
        status={'worker':True,'workerClients':1,'workerRunId':'0c5ae534-6479-4afa-a093-987a18fe9754','workerObservedBlocks':[15,16,29]}
        first=s.worker_evidence(status,None,'t1'); self.assertFalse(first['confirmed'])
        second=s.worker_evidence(status,first,'t2'); self.assertTrue(second['confirmed'])
        changed=dict(status,workerRunId='c6875184-a29c-4a05-8f1d-32a47630334a')
        self.assertFalse(s.worker_evidence(changed,second,'t3')['confirmed'])
        self.assertIsNone(s.worker_evidence(dict(status,workerClients=2),second,'t3'))
        self.assertIsNone(s.worker_evidence(dict(status,workerObservedBlocks=[]),second,'t3'))
        self.assertIsNone(s.worker_evidence(dict(status,workerRunId='invalid'),second,'t3'))
        stale=dict(first,seen=time.monotonic()-31)
        self.assertFalse(s.worker_evidence(status,stale,'t3')['confirmed'])
    def test_graph_worker_proof_is_typed_fresh_monotonic_and_has_no_layers(self):
        import time
        status={'worker':True,'workerClients':1,'workerRunId':'0c5ae534-6479-4afa-a093-987a18fe9754','workerObservedBlocks':[15], 'workerComputeProofVersion':1,'workerComputeSuccessCount':4}
        first=s.worker_evidence(status,None,'t1')
        self.assertEqual((first['kind'],first['blocks'],first['graph_success_count']),('rpc_graph_success',[15],4))
        self.assertFalse(first['confirmed'])
        self.assertEqual(s.worker_evidence(dict(status,workerObservedBlocks=[]),None,'t')['blocks'],[])
        self.assertEqual(s.worker_evidence(dict(status,workerObservedBlocks=None),None,'t')['blocks'],[])
        self.assertTrue(s.worker_evidence(status,first,'t2')['confirmed'])
        for change in ({'workerComputeProofVersion':True},{'workerComputeProofVersion':2},{'workerComputeSuccessCount':True},{'workerComputeSuccessCount':0},{'workerComputeSuccessCount':-1},{'workerComputeSuccessCount':2**53},{'workerObservedBlocks':[True]},{'workerClients':True},{'workerClients':2},{'workerRunId':'bad'}):
            self.assertIsNone(s.worker_evidence(dict(status,**change),first,'t2'))
        self.assertIsNone(s.worker_evidence(dict(status,workerComputeSuccessCount=3),first,'t2'))
        self.assertFalse(s.worker_evidence(status,dict(first,seen=time.monotonic()-31),'t2')['confirmed'])
        self.assertFalse(s.worker_evidence(dict(status,workerRunId='c6875184-a29c-4a05-8f1d-32a47630334a'),first,'t2')['confirmed'])
        self.assertEqual(s.worker_evidence(dict(status,workerComputeProofVersion=None,workerComputeSuccessCount=None),None,'t')['kind'],'repack_observed')

    def test_cluster_correlated_workers_and_partial(self):
        import time
        metrics={k:s.metric() for k in s.METRICS}; metrics['loaded_model']=s.metric('model','llm:/props','t')
        head={'id':'head','state':'online','metrics':metrics,'_rpc':['192.168.1.9:50052','192.168.1.10:50052'],'_rpc_at':'t'}
        proof={'confirmed':True,'blocks':[15,16,29],'observed_at':'t','seen':time.monotonic()}
        worker={'id':'w1','state':'online','metrics':{k:s.metric() for k in s.METRICS},'connectivity':{'distai':'online'},'_worker_evidence':proof}
        pending={'id':'w2','state':'online','metrics':{k:s.metric() for k in s.METRICS},'connectivity':{'distai':'online'},'_worker_evidence':None}
        private={'head':{'verified':True,'addresses':['192.168.1.8']},'w1':{'verified':True,'eligible':True,'addresses':['192.168.1.9'],'ports':dict(s.DEFAULT_PORTS)},'w2':{'verified':True,'eligible':True,'addresses':['192.168.1.10'],'ports':dict(s.DEFAULT_PORTS)}}
        cluster=s.cluster_snapshot([head,worker,pending],private,{})
        self.assertEqual(cluster['state'],'degraded'); self.assertEqual(cluster['assignments'][1]['observed_layers'],[15,16,29]); self.assertEqual(cluster['assignments'][2]['observed'],'configured')
        pending['_worker_evidence']={'confirmed':True,'blocks':[],'kind':'rpc_graph_success','graph_success_count':9,'observed_at':'t','seen':time.monotonic()}
        mixed=s.cluster_snapshot([head,worker,pending],private,{})
        self.assertEqual(mixed['state'],'active')
        self.assertEqual(mixed['assignments'][2]['observed_layers'],[])
        self.assertEqual(mixed['assignments'][2]['proof_kind'],'rpc_graph_success')
        self.assertEqual(mixed['assignments'][2]['graph_success_count'],9)
        pending['_worker_evidence']=proof
        self.assertEqual(s.cluster_snapshot([head,worker,pending],private,{})['state'],'active')
        proof['seen']=time.monotonic()-31
        self.assertEqual(s.cluster_snapshot([head,worker,pending],private,{})['state'],'unknown')
    def test_pool_exclusions(self):
        def d(name,state,adb='online'): return {'id':name,'state':state,'connectivity':{'adb':adb}}
        devices=[d('ready','online'),d('unknown','unknown'),d('pending','pending'),d('leased','unknown','suspended')]
        private={x['id']:{'eligibility_known':x['id']=='ready'} for x in devices}
        self.assertEqual(s.excluded_devices(devices,private,devices[:1]),[
            {'device_id':'unknown','reason':'eligibility_unknown'},
            {'device_id':'pending','reason':'pending'},
            {'device_id':'leased','reason':'suspended'}])
    def test_cpu_actual_excerpt_and_reset(self):
        first=s.cpu_ticks('cpu  2606509 1256358 1517070 26805371 15548 0 87020 0 0 0\ncpu0 1 2 3\n')
        self.assertEqual(first,(32287876,26820919))
        self.assertEqual(s.cpu_rate(first,(first[0]+100,first[1]+75)),25)
        self.assertIsNone(s.cpu_rate(None,first)); self.assertIsNone(s.cpu_rate(first,(1,1)))
        self.assertIsNone(s.cpu_ticks('cpu malformed'))
    def test_metrics_actual_excerpt(self):
        data='# TYPE llamacpp:tokens_predicted_total counter\nllamacpp:tokens_predicted_total 40\nllamacpp:requests_processing 0\n'
        self.assertEqual(s.parse_prometheus(data),{'tokens_predicted_total':40.0,'requests_processing':0.0})
        self.assertEqual(s.parse_prometheus('llamacpp:tokens_predicted_total NaN\n'),{})
    def test_final_generation_rate(self):
        self.assertEqual(s.final_rate({'timings':{'predicted_per_second':78.6}}),78.6)
        self.assertIsNone(s.final_rate({'timings':{'predicted_per_second':float('nan')}}))
    def test_disconnect_shuts_down_upstream(self):
        import socket,threading
        client,server=socket.socketpair(); up,peer=socket.socketpair(); stop=threading.Event()
        worker=threading.Thread(target=s.monitor_disconnect,args=(server,up,stop)); worker.start()
        client.close(); peer.settimeout(2); self.assertEqual(peer.recv(1),b''); worker.join(2)
        self.assertFalse(worker.is_alive()); server.close(); up.close(); peer.close()
class SafetyTests(unittest.TestCase):
    def test_timed_request_allows_slow_headers_within_absolute_budget(self):
        import http.server,threading,time
        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                time.sleep(.08)
                self.send_response(200);self.send_header('Content-Length','2');self.end_headers();self.wfile.write(b'ok')
            def log_message(self,*a):pass
        srv=http.server.HTTPServer(('127.0.0.1',0),Handler)
        thread=threading.Thread(target=srv.serve_forever,daemon=True);thread.start()
        try:
            with s.phone_open(f'http://127.0.0.1:{srv.server_port}/slow',timeout=.02,deadline=time.monotonic()+1) as response:
                self.assertEqual(response.read(),b'ok')
        finally:srv.shutdown();srv.server_close();thread.join()
    def test_cancel_retained_or_idle_and_complete_released(self):
        import unittest.mock
        claims=[('a','secret')]; released=[]
        with unittest.mock.patch.multiple(s,release_claims=lambda x:released.append(x),idle_confirmed=lambda host,port:False):
            self.assertFalse(s.settle_claims(claims,False,True,'host'))
            self.assertFalse(s.settle_claims(claims,False,False,'host'))
            self.assertTrue(s.settle_claims(claims,True,True,'host'))
        self.assertEqual(len(released),1)
        with unittest.mock.patch.multiple(s,release_claims=lambda x:released.append(x),idle_confirmed=lambda host,port:True):
            self.assertTrue(s.settle_claims(claims,False,True,'host'))
        self.assertEqual(len(released),2)
    def test_mixed_port_rpc_membership(self):
        headports={'rpc':62052,'status':62053,'api':8080,'bench':62059}; old=dict(s.DEFAULT_PORTS)
        private={'head':{'verified':True,'addresses':['192.168.1.1'],'ports':headports},'old':{'verified':True,'addresses':['192.168.1.2'],'ports':old},'new':{'verified':True,'addresses':['192.168.1.3'],'ports':headports}}
        endpoints=s.rpc_addresses(['llama','--rpc','192.168.1.2:50052,192.168.1.3:62052'])
        self.assertEqual(s.resolve_members('head',endpoints,private),{'head','old','new'})
        with self.assertRaises(ValueError): s.resolve_members('head',['192.168.1.3:50052'],private)
        with self.assertRaises(ValueError): s.resolve_members('head',['127.0.0.1:50052'],private)
        self.assertEqual(s.resolve_members('head',['127.0.0.1:62052'],private),{'head'})
    def test_timed_open_bounds_slow_headers_and_body(self):
        import socket,threading,time
        for slow_header in (True,False):
            listener=socket.socket(); listener.bind(('127.0.0.1',0)); listener.listen(); listener.settimeout(2)
            port=listener.getsockname()[1]; stop=threading.Event()
            def serve():
                try:
                    client,_=listener.accept(); client.settimeout(1)
                    with client:
                        client.recv(4096)
                        client.sendall(b'HTTP/1.1 200 OK\r\n' if slow_header else b'HTTP/1.1 200 OK\r\nContent-Length: 10000\r\n\r\n')
                        while not stop.wait(.02): client.sendall(b'X')
                except OSError: pass
            thread=threading.Thread(target=serve,daemon=True); thread.start(); started=time.monotonic()
            try:
                try:
                    with s.phone_open(f'http://127.0.0.1:{port}/files/test.gguf',timeout=2,deadline=time.monotonic()+.25) as response:
                        self.assertLess(len(response.read(10000)),10000)
                except (OSError,ValueError,TimeoutError,__import__('http').client.HTTPException):
                    pass
                self.assertLess(time.monotonic()-started,1.5)
            finally:
                stop.set(); listener.close(); thread.join(2)
    def test_device_port_configuration_validation(self):
        import unittest.mock,subprocess
        default=dict(s.DEFAULT_PORTS); self.assertEqual(s.parse_device_ports(b'{}'),default)
        changed=s.parse_device_ports(b'{"rpc":62052,"status":62053,"bench":62059}')
        self.assertEqual(changed,{'rpc':62052,'status':62053,'api':8080,'bench':62059})
        for raw in [b'[]',b'{"rpc":true}',b'{"rpc":8081}',b'{"rpc":50053}',b'{"extra":1}',b'{"rpc":62052,"rpc":62053}',b'{"rpc":65536}']:
            with self.assertRaises(ValueError): s.parse_device_ports(raw)
        missing=types.SimpleNamespace(returncode=1,stdout=b'',stderr=b'cat: files/ports.json: No such file or directory\n')
        other=types.SimpleNamespace(returncode=1,stdout=b'',stderr=b'run-as: permission denied\n')
        with unittest.mock.patch.object(s.subprocess,'run',return_value=missing): self.assertEqual(s.read_device_ports('transport'),default)
        with unittest.mock.patch.object(s.subprocess,'run',return_value=other):
            with self.assertRaises(ValueError): s.read_device_ports('transport')
    def test_idle_waits_for_busy_then_three_idle_samples(self):
        import io,unittest.mock
        clock=[0]; samples=iter([1,1,0,0,1,0,0,0]); calls=[]
        def opening(*a,**k):
            value=next(samples); calls.append(value)
            return io.BytesIO(('llamacpp:requests_processing %s\nllamacpp:requests_deferred 0\n'%value).encode())
        with unittest.mock.patch.object(s,'phone_open',opening), unittest.mock.patch.object(s.time,'monotonic',lambda:clock[0]), unittest.mock.patch.object(s.time,'sleep',lambda delay:clock.__setitem__(0,clock[0]+delay)):
            self.assertTrue(s.idle_confirmed('host'))
        self.assertEqual(calls,[1,1,0,0,1,0,0,0])
    def test_idle_always_busy_or_unknown_fails_closed(self):
        import io,unittest.mock
        clock=[0]
        def busy(*a,**k): return io.BytesIO(b'llamacpp:requests_processing 1\nllamacpp:requests_deferred 0\n')
        with unittest.mock.patch.object(s,'phone_open',busy), unittest.mock.patch.object(s.time,'monotonic',lambda:clock[0]), unittest.mock.patch.object(s.time,'sleep',lambda delay:clock.__setitem__(0,clock[0]+delay)):
            self.assertFalse(s.idle_confirmed('host'))
        self.assertEqual(clock[0],10)
        with unittest.mock.patch.object(s,'phone_open',lambda *a,**k:io.BytesIO(b'llamacpp:requests_processing 0\n')):
            self.assertFalse(s.idle_confirmed('host'))
    def test_sse_line_limit(self):
        import io
        with self.assertRaises(ValueError): list(s.iter_sse_lines(io.BytesIO(b'x'*65537+b'\n')))
        self.assertEqual(list(s.iter_sse_lines(io.BytesIO(b'data: ok\n'))),[b'data: ok\n'])
    def test_rpc_membership_is_fail_closed(self):
        p={'head':{'verified':True,'addresses':['100.64.0.102']},'worker':{'verified':True,'addresses':['192.168.1.9'],'ports':dict(s.DEFAULT_PORTS)}}
        self.assertEqual(s.rpc_addresses(['llama','--rpc','127.0.0.1:50052,192.168.1.9:50052']),['127.0.0.1:50052','192.168.1.9:50052'])
        self.assertEqual(s.resolve_members('head',['192.168.1.9:50052'],p),{'head','worker'})
        with self.assertRaises(ValueError): s.resolve_members('head',['192.168.1.10:50052'],p)
        with self.assertRaises(ValueError): s.rpc_addresses(['llama','--rpc','8.8.8.8:50052'])
        with self.assertRaises(ValueError): s.rpc_addresses(['llama','--rpc=192.168.1.9:50052'])
    def test_no_proxy_and_no_redirect(self):
        import http.server,threading,urllib.error,unittest.mock
        seen=[]
        class Redirect(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                seen.append(self.path); self.send_response(302); self.send_header('Location','/other'); self.end_headers()
            def log_message(self,*a): pass
        srv=http.server.HTTPServer(('127.0.0.1',0),Redirect)
        thread=threading.Thread(target=srv.serve_forever,daemon=True); thread.start()
        try:
            with unittest.mock.patch.dict('os.environ',{'http_proxy':'http://127.0.0.1:1','no_proxy':''}):
                with self.assertRaises(urllib.error.HTTPError): s.phone_open(f'http://127.0.0.1:{srv.server_port}/start',timeout=2)
            self.assertEqual(seen,['/start'])
        finally: srv.shutdown(); srv.server_close(); thread.join()
    def test_claim_failure_rolls_back_prior_pinned_claim(self):
        import contextlib,unittest.mock
        class Fake:
            def __init__(self): self.released=[]; self.claimed=[]
            def device_lock(self,*a,**k): return contextlib.nullcontext()
            def lease(self,*a): return None
            def read(self): return {'head':'100.64.0.1:5555','worker':'100.64.0.2:5555'}
            def device_identity(self,n): return {'serial':{'head':'a','worker':'b'}[n]}
            def claim(self,serial,actor,ttl,uncertain_reason=None):
                self.assert_reason=uncertain_reason; self.claimed.append(serial)
                if serial=='b': raise ValueError('occupied')
                return {'token':'secret'}
            def release(self,serial,actor,token): self.released.append(serial)
        fake=Fake(); p={n:{'verified':True,'identity':{'serial':serial},'transport':host+':5555','addresses':[host],'ports':dict(s.DEFAULT_PORTS)} for n,serial,host in [('head','a','100.64.0.1'),('worker','b','100.64.0.2')]}
        def identity(adb,t): return {'serial':'a' if t.startswith('100.64.0.1') else 'b'}
        def addresses(t): return [t.split(':')[0]]
        def info(url): return {'worker':True,'apiReady':True,'model_alias':'model','is_sleeping':False}
        with unittest.mock.patch.multiple(s,REG=fake,Adb=lambda **k:None,physical_identity=identity,device_addresses=addresses,read_device_ports=lambda *a:dict(s.DEFAULT_PORTS),coordinator_command=lambda *a:['llama','--rpc','100.64.0.2:50052'],coordinator_generation_hash=lambda *a:'a'*64,adb_run=lambda *a:'Thermal Status: 0',getjson=info):
            with self.assertRaises(ValueError): s.claim_members('head','model',p)
        self.assertEqual(fake.claimed,['a','b']); self.assertEqual(fake.released,['a']); self.assertEqual(fake.assert_reason,'inference_completion_unconfirmed')
    def test_generation_identity_probe_distinguishes_same_gone_and_unknown(self):
        import subprocess,unittest.mock
        boot='11111111-2222-3333-4444-555555555555'; runtime={'pid':4242,'start_ticks':987,'boot_id':boot,'cmd_sha256':'c'*64}
        def stat(pid=4242,comm='libllamaserver_',start=987): return f'{pid} ({comm}) '+' '.join(['S']+['0']*18+[str(start)]+['0']*5)
        seen=[]
        def answer(text):
            def adb(transport,*args):
                seen.append(args); return text
            return adb
        with unittest.mock.patch.object(s,'adb_run',answer(stat()+'\n'+boot+'\n')): self.assertIs(s.coordinator_generation_unchanged('t',runtime),True)
        self.assertEqual(len(seen),1); self.assertEqual(len(seen[0]),1); self.assertIn('/proc/4242/stat',seen[0][0]); self.assertIn('boot_id',seen[0][0])
        for changed in ('ABSENT\n'+boot,stat()+'\n'+boot.replace('1','9'),stat(start=988)+'\n'+boot,stat(comm='sh')+'\n'+boot,stat(pid=4243)+'\n'+boot):
            with unittest.mock.patch.object(s,'adb_run',answer(changed)): self.assertIs(s.coordinator_generation_unchanged('t',runtime),False)
        for unknown in ('',boot,stat(),'garbage\n'+boot,stat()+'\nnot-a-boot-id',stat()+'\n'+boot+'\nextra','4242 (libllamaserver_) S 0\n'+boot):
            with unittest.mock.patch.object(s,'adb_run',answer(unknown)):
                with self.assertRaises(ValueError): s.coordinator_generation_unchanged('t',runtime)
        with unittest.mock.patch.object(s,'adb_run',side_effect=subprocess.TimeoutExpired('adb',3)):
            with self.assertRaises(subprocess.TimeoutExpired): s.coordinator_generation_unchanged('t',runtime)
        for invalid in (dict(runtime,pid='4242'),dict(runtime,pid=0),dict(runtime,start_ticks=None),dict(runtime,boot_id=1)):
            with unittest.mock.patch.object(s,'adb_run',side_effect=AssertionError('must not query')):
                with self.assertRaises(ValueError): s.coordinator_generation_unchanged('t',invalid)
    def test_basic_tick_revalidates_coordinator_generation(self):
        import contextlib,copy,hashlib,io,subprocess,time,unittest.mock
        identity={'serial':'physical','model':'Phone'}; transport='100.64.0.1:35353'; ports=dict(s.DEFAULT_PORTS); model='/models/test.gguf'
        reg=types.SimpleNamespace(root=Path('state'),lease_path=lambda serial:types.SimpleNamespace(exists=lambda:False))
        boot='11111111-2222-3333-4444-555555555555'; runtime={'pid':4242,'start_ticks':987,'boot_id':boot,'cmd_sha256':'c'*64}
        same='4242 (libllamaserver_) '+' '.join(['S']+['0']*18+['987']+['0']*5)+'\n'+boot+'\n'
        metrics={k:s.metric() for k in s.METRICS}; metrics['thermal_status']=s.metric(0,'adb:dumpsys thermalservice','old')
        def previous(**extra):
            base={'_identity_hash':hashlib.sha256(b'physical').hexdigest(),'_transport_hash':hashlib.sha256(transport.encode()).hexdigest(),'_verified_at':time.time(),'_ports':ports,'_addresses':['100.64.0.1'],'last_seen_at':'old','connectivity':{'adb':'online','distai':'online','llm':'online'},'metrics':copy.deepcopy(metrics),
                '_rpc':[],'_rpc_at':'detailed','_generation_hash':s.runtime_identity_hash(runtime),'_generation_identity':dict(runtime),'_generation_model':model,'_generation_fresh':True}
            base.update(extra); return base
        state={'alias':model}
        def get(url):
            if url.endswith('/status'): return {'worker':True,'apiReady':True,'coordinator':True}
            return {'model_alias':state['alias'],'is_sleeping':False}
        def tick(old,answer,**patches):
            probes=[]
            def adb(t,*args):
                probes.append(args)
                if len(args)!=1 or not args[0].startswith('run-as com.distai.app sh -c'): raise AssertionError('basic tick ran an unexpected adb read')
                if isinstance(answer,BaseException): raise answer
                return answer
            kwargs=dict(REG=reg,CONTROL=None,lock=lambda *a,**k:contextlib.nullcontext(),physical_identity=lambda *a:self.fail('basic tick must not detail-probe'),adb_run=adb,safe_adb_run=lambda *a:None,getjson=get,
                phone_open=lambda *a,**k:io.BytesIO(b'llamacpp:tokens_predicted_total 50\nllamacpp:requests_processing 0\n'),
                coordinator_command=lambda *a:self.fail('unchanged generation must not be re-inspected'),coordinator_generation_identity=lambda *a:self.fail('unchanged generation must not be re-inspected'))
            kwargs.update(patches)
            with unittest.mock.patch.multiple(s,**kwargs): d,private=s.collect_one(('phone',transport,identity),old,False)
            return d,private,probes
        def cluster(d,private): return s.cluster_snapshot([d],{'phone':private},{})
        # Same native process: every basic tick is a fresh reading, so the overview no longer drops to unknown between detailed samples.
        d,private,probes=tick(previous(),same)
        self.assertEqual(len(probes),1); self.assertIs(d['_generation_fresh'],True); self.assertNotIn('_generation_carried',d)
        self.assertEqual(d['_generation_hash'],s.runtime_identity_hash(runtime)); self.assertEqual(d['_rpc'],[]); self.assertNotEqual(d['_rpc_at'],'detailed')
        result=cluster(d,private); self.assertEqual((result['state'],result['evidence']['detail'],result['evidence']['runtime_stale']),('active','single_device_runtime_confirmed',False))
        self.assertEqual(result['evidence']['runtime_confirmed_at'],d['_rpc_at'])
        again,private,probes=tick(d,same); self.assertEqual(len(probes),1); self.assertIs(again['_generation_fresh'],True)
        # Inconclusive probe: the earlier reading is kept, but only as a labelled cached confirmation.
        for failure in (subprocess.TimeoutExpired('adb',3),subprocess.CalledProcessError(1,'adb'),OSError('adb missing'),'unreadable'):
            d,private,probes=tick(previous(),failure)
            self.assertNotIn('_generation_fresh',d); self.assertIs(d['_generation_carried'],True); self.assertEqual(d['_rpc_at'],'detailed'); self.assertEqual(d['_generation_identity'],runtime)
            result=cluster(d,private); self.assertEqual((result['state'],result['evidence']['detail'],result['evidence']['runtime_stale']),('active','single_device_runtime_last_confirmed',True))
            self.assertEqual(result['evidence']['runtime_confirmed_at'],'detailed')
        recovered,private,_=tick(d,same); self.assertIs(recovered['_generation_fresh'],True); self.assertNotIn('_generation_carried',recovered)
        # Definite change: the replaced process is inspected in the same tick instead of waiting for the next detailed sample.
        replacement={'pid':5000,'start_ticks':2000,'boot_id':boot,'cmd_sha256':'d'*64}
        for gone in ('ABSENT\n'+boot,same.replace(' 987 ',' 988 '),same.replace(boot,'99999999-2222-3333-4444-555555555555')):
            d,private,probes=tick(previous(),gone,coordinator_command=lambda *a:['binary','-m',model,'--rpc','100.64.0.2:50052'],coordinator_generation_identity=lambda *a:dict(replacement))
            self.assertEqual(d['_rpc'],['100.64.0.2:50052']); self.assertEqual(d['_generation_hash'],s.runtime_identity_hash(replacement)); self.assertEqual(d['_generation_identity'],replacement)
            self.assertIs(d['_generation_fresh'],True); self.assertNotIn('_generation_carried',d)
        def unavailable(*a): raise ValueError('coordinator process ambiguous')
        d,private,probes=tick(previous(),'ABSENT\n'+boot,coordinator_command=unavailable,coordinator_generation_identity=unavailable)
        for key in ('_rpc','_generation_hash','_generation_identity','_generation_fresh','_generation_carried'): self.assertNotIn(key,d)
        self.assertEqual(cluster(d,private)['evidence']['detail'],'coordinator_unverified')
        # A different loaded model is a definite change even if the old pid still answered.
        state['alias']='/models/other.gguf'
        d,private,probes=tick(previous(),AssertionError('identity of another model must not be probed'),coordinator_command=unavailable,coordinator_generation_identity=unavailable)
        self.assertEqual(probes,[]); self.assertNotIn('_rpc',d); self.assertNotIn('_generation_fresh',d)
        state['alias']=model
        # A reading without a verified identity keeps the earlier cached behaviour and is never promoted.
        legacy=previous(); [legacy.pop(k) for k in ('_generation_identity','_generation_model','_generation_fresh')]
        d,private,probes=tick(legacy,AssertionError('no identity to probe'))
        self.assertEqual(probes,[]); self.assertEqual(d['_rpc'],[]); self.assertNotIn('_generation_fresh',d); self.assertNotIn('_generation_carried',d)
        self.assertEqual(cluster(d,private)['state'],'unknown')
        # Outside the window anchored at the last detailed sample nothing is carried or probed.
        d,private,probes=tick(previous(_verified_at=time.time()-71),AssertionError('expired reading must not be probed'))
        self.assertEqual(probes,[]); self.assertNotIn('_rpc',d); self.assertNotIn('_generation_fresh',d)
    def test_snapshot_hides_every_private_device_field(self):
        import unittest.mock
        device={'id':'phone','display_name':'Phone','metrics':{},'_generation_identity':{'pid':1},'_generation_carried':True,'_generation_model':'/m','_future_private':1}
        handler=s.Handler.__new__(s.Handler); handler.path='/api/snapshot'; handler.allowed=lambda:True; sent=[]
        handler.reply=lambda status,data:sent.append((status,data))
        with unittest.mock.patch.dict(s.CACHE,{'devices':[device]}): handler.do_GET()
        self.assertEqual(sent[0][0],200); self.assertEqual(sent[0][1]['devices'],[{'id':'phone','display_name':'Phone','metrics':{}}]); self.assertIn('_future_private',device)
if __name__=='__main__': unittest.main()




































