import importlib.util
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path

HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(HERE.parent/'fleet'))
from registry import Registry, lock
spec=importlib.util.spec_from_file_location('reconnect',HERE/'reconnect.py')
mod=importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)

class FakeAdb:
    timeout=2
    def __init__(self, adverts='', devices=(), identities=None, fail=False):
        self.adverts=adverts; self.online=set(devices); self.identities=identities or {}; self.fail=fail; self.calls=[]
    def run(self,args):
        self.calls.append(args)
        if self.fail: raise TimeoutError()
        if args[:2]==['mdns','services']: return self.adverts.encode()
        if args[0]=='connect': self.online.add(args[1]); return b'connected'
        raise AssertionError(args)
    def devices(self): return [{'serial':x,'state':'device'} for x in self.online]

def physical(adb, endpoint): return adb.identities[endpoint]

class RecoveryAdb:
    timeout=2
    def __init__(self, desired='<map><boolean name="worker_desired" value="true" /></map>', display='mScreenState=OFF\n', package='User 0: stopped=false\n', process_absent=True, fail_start=False):
        self.desired,self.display,self.package,self.process_absent,self.fail_start=desired,display,package,process_absent,fail_start; self.calls=[]; self.identities={'192.0.2.1:5555':{'serial':'ABC123','model':'Phone'}}
    def run(self,args):
        self.calls.append(tuple(args))
        if args==['mdns','services']: return b''
        raise AssertionError(args)
    def devices(self): return [{'serial':'192.0.2.1:5555','state':'device'}]
    def shell(self, transport, args):
        self.calls.append((transport,args))
        if args==['getprop','ro.serialno']: return b'ABC123'
        if args==['getprop','ro.product.model']: return b'Phone'
        if args[:3]==['run-as','com.distai.app','cat']: return self.desired.encode()
        if args[:2]==['sh','-c']:
            if self.process_absent: return b'ABSENT\n'
            return b'PRESENT\n'
        if args==['dumpsys','display']: return self.display.encode()
        if args==['dumpsys','package','com.distai.app']: return self.package.encode()
        if args[:2]==['am','start-foreground-service']:
            if self.fail_start: raise TimeoutError()
            return b'Starting'
        raise AssertionError(args)

class Tests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.reg=Registry(Path(self.tmp.name)/'registry.json')
        self.ident={'serial':'ABC123','model':'Phone'}
        self.reg.update('Phone',None); self.reg.bind('Phone','192.0.2.1:5555',self.ident)
    def tearDown(self): self.tmp.cleanup()
    def run_case(self,adb): return mod.run_once(self.reg,adb,physical,lock)['devices']['Phone']
    def test_changed_port(self):
        adb=FakeAdb('adb-ABC123-xyz _adb-tls-connect._tcp 192.0.2.1:33333',identities={'192.0.2.1:33333':self.ident})
        result=self.run_case(adb); self.assertEqual(self.reg.read()['Phone'],'192.0.2.1:33333'); self.assertEqual(result['observed_port'],'33333')
    def test_mdns_collision_suffix_with_space_is_recovered(self):
        endpoint='192.0.2.1:39795'
        adb=FakeAdb('adb-ABC123-xyz (2)\t_adb-tls-connect._tcp\t'+endpoint,identities={endpoint:self.ident})
        result=self.run_case(adb); self.assertEqual(self.reg.read()['Phone'],endpoint);self.assertEqual(result['transport_kind'],'tls')
    def test_registered_legacy_mdns_can_recover_address_without_becoming_tls(self):
        endpoint='192.0.2.2:5555'
        adb=FakeAdb('adb-ABC123\t_adb._tcp\t'+endpoint,identities={endpoint:self.ident})
        result=self.run_case(adb);self.assertEqual(self.reg.read()['Phone'],endpoint);self.assertNotIn('transport_kind',result)
    def test_working_registered_transport_is_not_replaced_by_advertisement(self):
        current='192.0.2.1:5555'; advertised='192.0.2.1:33333'
        adb=FakeAdb('adb-ABC123-x _adb-tls-connect._tcp '+advertised,[current,advertised],{current:self.ident,advertised:self.ident})
        self.assertEqual(self.run_case(adb)['outcome'],'connected')
        self.assertEqual(self.reg.read()['Phone'],current)
    def test_wrong_registered_identity_can_recover_to_verified_advertisement(self):
        current='192.0.2.1:5555'; advertised='192.0.2.1:33333'
        adb=FakeAdb('adb-ABC123-x _adb-tls-connect._tcp '+advertised,[current,advertised],{current:{'serial':'WRONG','model':'Phone'},advertised:self.ident})
        self.assertEqual(self.run_case(adb)['outcome'],'connected')
        self.assertEqual(self.reg.read()['Phone'],advertised)
    def test_wrong_device(self):
        adb=FakeAdb('adb-ABC123-xyz _adb-tls-connect._tcp 192.0.2.1:33333',identities={'192.0.2.1:33333':{'serial':'OTHER','model':'Phone'}})
        self.assertEqual(self.run_case(adb)['outcome'],'identity_mismatch'); self.assertEqual(self.reg.read()['Phone'],'192.0.2.1:5555')
    def test_unknown_advertisement(self):
        adb=FakeAdb('adb-OTHER-xyz _adb-tls-connect._tcp 192.0.2.1:33333'); self.run_case(adb)
        self.assertFalse(any(c == ['connect','192.0.2.1:33333'] for c in adb.calls))
    def test_already_connected(self):
        endpoint='192.0.2.1:33333'; adb=FakeAdb('adb-ABC123-x _adb-tls-connect._tcp '+endpoint,[endpoint],{endpoint:self.ident})
        self.assertEqual(self.run_case(adb)['outcome'],'connected'); self.assertFalse(any(c[0]=='connect' for c in adb.calls))
    def test_lease(self):
        with self.reg.device_lock('ABC123'): self.reg.claim('ABC123','tester',60)
        adb=FakeAdb('adb-ABC123-x _adb-tls-connect._tcp 192.0.2.1:33333')
        self.assertEqual(self.run_case(adb)['outcome'],'leased'); self.assertFalse(any(c[0]=='connect' for c in adb.calls))
    def test_missing_mdns_retains_kind_through_lease_and_unavailable(self):
        endpoint='192.0.2.1:5555'
        self.reg._atomic_json(self.reg.root/'reconnect-status.json', {'devices':{'Phone':{'last_known_transport':endpoint,'transport_kind':'tls'}}})
        with self.reg.device_lock('ABC123'): token=self.reg.claim('ABC123','tester',60)
        result=self.run_case(FakeAdb()); self.assertEqual(result['outcome'],'leased'); self.assertEqual(result['transport_kind'],'tls')
        with self.reg.device_lock('ABC123'): self.reg.release('ABC123','tester',token['token'])
        result=self.run_case(FakeAdb()); self.assertEqual(result['transport_kind'],'tls')
        adb=FakeAdb(identities={endpoint:self.ident}); result=self.run_case(adb)
        self.assertEqual(result['outcome'],'connected'); self.assertEqual(result['transport_kind'],'tls')
    def test_registered_endpoint_without_kind(self):
        endpoint='192.0.2.1:5555'; adb=FakeAdb(identities={endpoint:self.ident})
        self.assertEqual(self.run_case(adb)['outcome'],'connected'); self.assertIn(['connect',endpoint],adb.calls)
    def test_usb_serial_not_network(self):
        self.reg.bind('Phone','ABC123',self.ident,rebind=True); adb=FakeAdb(); self.run_case(adb)
        self.assertFalse(any(c[0]=='connect' for c in adb.calls))
    def test_timeout_and_atomic_status(self):
        adb=FakeAdb(fail=True); self.run_case(adb)
        self.assertEqual(self.reg.read()['Phone'],'192.0.2.1:5555')
        data=json.loads((self.reg.root/'reconnect-status.json').read_text()); self.assertIn('Phone',data['devices'])
        self.assertFalse(list(self.reg.root.glob('.identity-*.tmp')))
    def test_worker_recovery_policy_is_absent_by_default_and_identity_bound(self):
        self.assertFalse(mod.recovery_policy(self.reg.root/'reconnect-worker-recovery-policy.json',self.ident))
        path=self.reg.root/'reconnect-worker-recovery-policy.json'
        path.write_text(json.dumps({'devices':{'ABC123':{'model':'Phone','worker_recovery':True}}}),encoding='utf8')
        self.assertTrue(mod.recovery_policy(path,self.ident))
        self.assertFalse(mod.recovery_policy(path,dict(self.ident,model='Other')))
    def test_worker_desired_and_display_parser_fail_closed(self):
        self.assertTrue(mod.worker_desired('<map><boolean name="worker_desired" value="true" /></map>'))
        for value in ('<map/>','<map><boolean name="worker_desired" value="false" /></map>','bad'):
            self.assertFalse(mod.worker_desired(value))
        self.assertTrue(mod.display_off('mScreenState=OFF\n'))
        self.assertFalse(mod.display_off('mScreenState=ON\n'))
        self.assertFalse(mod.display_off('mScreenState=OFF\nmScreenState=ON\n'))
        self.assertFalse(mod.display_off('mScreenState=OFF\nmScreenState=UNKNOWN\n'))
        self.assertFalse(mod.display_off('DisplayDeviceInfo{Main: type INTERNAL, state OFF, committedState UNKNOWN}\n'))
        self.assertFalse(mod.display_off('DisplayDeviceInfo{"Main": type INTERNAL, state OFF}\nDisplayDeviceInfo{"Cover": type INTERNAL, state ON}\n'))
    def test_pidof_shell_rc_normalization(self):
        class Shell:
            def __init__(self,value): self.value=value
            def shell(self,*args): return self.value
        self.assertEqual(mod.app_process_state(Shell(b'PRESENT\n'),'t'),'present')
        self.assertEqual(mod.app_process_state(Shell(b'ABSENT\n'),'t'),'absent')
        self.assertEqual(mod.app_process_state(Shell(b'UNKNOWN\n'),'t'),'unknown')
    def test_package_force_stop_gate_requires_exact_user0_false(self):
        self.assertTrue(mod.package_not_force_stopped('User 0: installed=true stopped=false\n'))
        self.assertTrue(mod.package_not_force_stopped('User 0:\nUser 0: enabled=true stopped=false hidden=false\nUser 0: permissions:\n'))
        self.assertFalse(mod.package_not_force_stopped('User 0: installed=true stopped=true\n'))
        self.assertFalse(mod.package_not_force_stopped('User 0: stopped=false\nUser 0: stopped=false\n'))
        self.assertFalse(mod.package_not_force_stopped('User 0: stopped=true stopped=false\n'))
        self.assertFalse(mod.package_not_force_stopped('unknown'))
    def test_recovery_gates_success_backoff_and_no_immediate_retry(self):
        policy=self.reg.root/'reconnect-worker-recovery-policy.json'
        policy.write_text(json.dumps({'devices':{'ABC123':{'model':'Phone','worker_recovery':True}}}),encoding='utf8')
        control=self.reg.root/'dashboard-cluster-control.json'
        control.write_text(json.dumps({'version':1,'state':'stopped','actor':None,'ids':[],'plan':{'historic':True}}),encoding='utf8')
        item={'_slot':'Phone','last_known_transport':'192.0.2.1:5555'}
        adb=RecoveryAdb(); mod.recover_worker(self.reg,adb,self.ident,'192.0.2.1:5555',lock,{},item,time.monotonic()+10)
        self.assertEqual(item['worker_recovery']['outcome'],'attempted_not_confirmed')
        self.assertEqual(self.reg.lease('ABC123'),None)
        self.assertIn(('192.0.2.1:5555',['am','start-foreground-service','--user','0','-n','com.distai.app/.NodeService','-a','worker_restore']),adb.calls)
        self.assertFalse(any(call[1][:2]==['input','keyevent'] or call[1][:3]==['am','start','-n'] for call in adb.calls))
        for state in ({'state':'active','actor':None,'ids':[]},{'state':'stopped','actor':'x','ids':[]}):
            control.write_text(json.dumps(dict({'version':1,'plan':None},**state)),encoding='utf8'); item={'_slot':'Phone','last_known_transport':'192.0.2.1:5555'}; mod.recover_worker(self.reg,RecoveryAdb(),self.ident,'192.0.2.1:5555',lock,{},item,time.monotonic()+10); self.assertEqual(item['worker_recovery']['outcome'],'controller_active')
        for adb in (RecoveryAdb(desired='<map/>'),RecoveryAdb(desired='bad'),RecoveryAdb(display='mScreenState=ON\n'),RecoveryAdb(process_absent=False),RecoveryAdb(package='User 0: stopped=true\n'),RecoveryAdb(package='malformed')):
            control.write_text(json.dumps({'version':1,'state':'stopped','actor':None,'ids':[],'plan':None}),encoding='utf8'); item={'_slot':'Phone','last_known_transport':'192.0.2.1:5555'}; mod.recover_worker(self.reg,adb,self.ident,'192.0.2.1:5555',lock,{},item,time.monotonic()+10); self.assertNotEqual(item['worker_recovery']['outcome'],'attempted_not_confirmed')
        failing=RecoveryAdb(fail_start=True); item={'_slot':'Phone','last_known_transport':'192.0.2.1:5555'}; mod.recover_worker(self.reg,failing,self.ident,'192.0.2.1:5555',lock,{},item,time.monotonic()+10)
        self.assertEqual(item['worker_recovery']['outcome'],'failed'); retry={'_slot':'Phone','last_known_transport':'192.0.2.1:5555'}; mod.recover_worker(self.reg,RecoveryAdb(),self.ident,'192.0.2.1:5555',lock,{},retry,time.monotonic()+10,{'ABC123':item['worker_recovery']},{}); self.assertEqual(retry['worker_recovery']['outcome'],'backoff')
    def test_run_once_recovery_uses_real_file_lock_once(self):
        (self.reg.root/'reconnect-worker-recovery-policy.json').write_text(json.dumps({'devices':{'ABC123':{'model':'Phone','worker_recovery':True}}}),encoding='utf8')
        (self.reg.root/'dashboard-cluster-control.json').write_text(json.dumps({'version':1,'state':'stopped','actor':None,'ids':[],'plan':{'historic':True}}),encoding='utf8')
        adb=RecoveryAdb()
        result=mod.run_once(self.reg,adb,physical,lock,deadline=10)['devices']['Phone']
        self.assertEqual(result['worker_recovery']['outcome'],'attempted_not_confirmed')
        self.assertEqual(self.reg.lease('ABC123'),None)
        self.assertIn(('192.0.2.1:5555',['am','start-foreground-service','--user','0','-n','com.distai.app/.NodeService','-a','worker_restore']),adb.calls)

class ControlTests(Tests):
    def setUp(self):
        super().setUp()
        (self.reg.root/'reconnect-worker-recovery-policy.json').write_text(json.dumps({'devices':{'ABC123':{'model':'Phone','control_recovery':True,'boot_watch':True}}}),encoding='utf8')
        (self.reg.root/'dashboard-cluster-control.json').write_text(json.dumps({'version':1,'state':'stopped','actor':None,'ids':[]}),encoding='utf8')
    def test_active_controller_target_exclusion_and_malformed_states(self):
        import copy
        path=self.reg.root/'dashboard-cluster-control.json'
        binding={'serial':'OTHER','model':'Pixel','transport':'192.0.2.9:5555','ports':{}}
        valid={'version':1,'state':'active','actor':'actor','instance_id':'opaque','error':None,'ids':['Pixel'],'bindings':{'Pixel':binding},'plan':{'coordinator_device_id':'Pixel','assignments':[{'device_id':'Pixel','role':'coordinator'}],'_bindings':{'Pixel':copy.deepcopy(binding)}}}
        def gate(state,slot='Phone',serial='ABC123'):
            path.write_text(json.dumps(state),encoding='utf8'); return mod.control_allows_target(path,slot,serial)
        self.assertTrue(gate(valid)); self.assertFalse(gate(valid,slot='Pixel')); self.assertFalse(gate(valid,serial='OTHER'))
        for field in ('claiming','starting','stopping','uncertain','unknown'):
            bad=copy.deepcopy(valid); bad['state']=field; self.assertFalse(gate(bad))
        for mutate in (lambda x:x.update(ids=['Pixel','Pixel']),lambda x:x.update(ids=[]),lambda x:x['plan']['assignments'].clear(),lambda x:x['plan']['_bindings'].clear(),lambda x:x['bindings']['Pixel'].update(serial=''),lambda x:x['plan'].update(coordinator_device_id='Other'),lambda x:x.update(actor=None),lambda x:x.update(error='uncertain')):
            bad=copy.deepcopy(valid); mutate(bad); self.assertFalse(gate(bad))
        adb=RecoveryAdb(); (self.reg.root/'reconnect-worker-recovery-policy.json').write_text(json.dumps({'devices':{'ABC123':{'model':'Phone','worker_recovery':True}}}),encoding='utf8')
        gate(valid); item={'_slot':'Phone'}; mod.recover_worker(self.reg,adb,self.ident,'192.0.2.1:5555',lock,{},item,time.monotonic()+10)
        self.assertEqual(item['worker_recovery']['outcome'],'attempted_not_confirmed')
    def test_worker_rechecks_controller_after_claim(self):
        import unittest.mock
        (self.reg.root/'reconnect-worker-recovery-policy.json').write_text(json.dumps({'devices':{'ABC123':{'model':'Phone','worker_recovery':True}}}),encoding='utf8')
        adb=RecoveryAdb(); item={'_slot':'Phone'}
        with unittest.mock.patch.object(mod,'control_allows_target',side_effect=[True,False]):
            mod.recover_worker(self.reg,adb,self.ident,'192.0.2.1:5555',lock,{},item,time.monotonic()+10)
        self.assertEqual(item['worker_recovery']['outcome'],'controller_active'); self.assertIsNone(self.reg.lease('ABC123'))
        self.assertFalse(any(isinstance(c,tuple) and c[1][:2]==['am','start-foreground-service'] for c in adb.calls if len(c)==2 and isinstance(c[1],list)))

    def test_control_recovery_gates_and_persisted_backoff(self):
        class ControlAdb(RecoveryAdb):
            def __init__(self): super().__init__(); self.guard=True; self.herd=False; self.tail=False; self.vpn='com.tailscale.ipn'; self.force=False; self.component='com.tailscale.ipn/.MainActivity'
            def shell(self,t,args):
                self.calls.append((t,args))
                if args==['getprop','ro.serialno']: return b'ABC123'
                if args==['getprop','ro.product.model']: return b'Phone'
                if args[:2]==['run-as','com.herd.phoneagent']: return ('<map><boolean name="enabled" value="%s" /></map>' % str(self.guard).lower()).encode()
                if args[:2]==['sh','-c']: return b'PRESENT' if self.herd else b'ABSENT'
                if args==['settings','get','secure','always_on_vpn_app']: return self.vpn.encode()
                if args==['ps','-A','-o','NAME']: return ('NAME\n'+('com.tailscale.ipn:ipn\n' if self.tail else 'system_server\n')).encode()
                if args[:2]==['dumpsys','package']: return ('User 0: ceDataInode=4 installed=true stopped=%s enabled=0\n' % str(self.force).lower()).encode()
                if args==['dumpsys','display']: return b'DisplayDeviceInfo{"Main": type INTERNAL, state OFF, committedState OFF}\n'
                if args[:3]==['cmd','package','resolve-activity']: return ('priority=0 preferredOrder=0 match=0x108000\n'+self.component+'\n').encode()
                if args[0] in ('am','input'): return b'ok'
                raise AssertionError(args)
        def run(adb,state=None,iteration=None,end=None):
            item={'_slot':'Phone'}; state={} if state is None else state; iteration={} if iteration is None else iteration
            mod.recover_controls(self.reg,adb,self.ident,'192.0.2.1:5555',item,end or time.monotonic()+10,state,iteration); return item,state,iteration
        import unittest.mock
        race=ControlAdb()
        with unittest.mock.patch.object(mod,'control_allows_target',side_effect=[True,False]):
            raced,_,_=run(race)
        self.assertEqual(raced['control_recovery']['outcome'],'controller_active'); self.assertIsNone(self.reg.lease('ABC123'))
        self.assertFalse(any(isinstance(c,tuple) and isinstance(c[1],list) and c[1][:2]==['am','start-foreground-service'] for c in race.calls))
        adb=ControlAdb(); item,state,it=run(adb)
        self.assertEqual(item['control_recovery']['outcome'],'herd_attempted_not_confirmed'); self.assertTrue(it['attempted']); self.assertIsNone(self.reg.lease('ABC123'))
        self.assertIn('herd_next_after',json.loads((self.reg.root/'reconnect-worker-recovery.json').read_text())['devices']['ABC123'])
        class Failure(ControlAdb):
            def shell(self,t,args):
                if args[:2]==['am','start-foreground-service']: raise TimeoutError()
                return super().shell(t,args)
        failed,state,_=run(Failure()); self.assertEqual(failed['control_recovery']['outcome'],'failed')
        persisted=json.loads((self.reg.root/'reconnect-worker-recovery.json').read_text())['devices']
        again=ControlAdb(); again.vpn='null'; self.assertEqual(run(again,persisted)[0]['control_recovery']['outcome'],'not_eligible_or_backoff')
        adb=ControlAdb(); adb.guard=False; item,state,it=run(adb)
        self.assertEqual(item['control_recovery']['outcome'],'tailscale_attempted_not_confirmed')
        self.assertIn(('192.0.2.1:5555',['input','keyevent','KEYCODE_SLEEP']),adb.calls)
        self.assertEqual(run(ControlAdb(),iteration={'attempted':True})[0],{'_slot':'Phone'})
        for change in ({'force':True},{'tail':True,'guard':False},{'vpn':'null','guard':False},{'component':'evil.pkg/.Main','guard':False}):
            adb=ControlAdb()
            for k,v in change.items(): setattr(adb,k,v)
            item,_,_=run(adb); self.assertNotIn(item.get('control_recovery',{}).get('outcome'),('herd_attempted_not_confirmed','tailscale_attempted_not_confirmed'))
        adb=ControlAdb(); adb.vpn='null'; item,_,_=run(adb,{'ABC123':{'herd_next_after':time.time()+60}}); self.assertEqual(item['control_recovery']['outcome'],'not_eligible_or_backoff')
        adb=ControlAdb(); item,_,_=run(adb,end=time.monotonic()+1); self.assertEqual(item['control_recovery']['outcome'],'budget')
        with self.reg.device_lock('ABC123'): lease=self.reg.claim('ABC123','other',60)
        self.assertEqual(run(ControlAdb())[0]['control_recovery']['outcome'],'leased_or_changed')
        with self.reg.device_lock('ABC123'): self.reg.release('ABC123','other',lease['token'])
    def test_control_backoff_reset_requires_continuous_observation_per_app(self):
        state={'ABC123':{'herd_attempts':3,'herd_next_after':9000,'tailscale_attempts':2,'tailscale_next_after':8000,'attempts':7,'next_after':777,'other':'keep'}}
        def update(t,herd='present',tail='present'):
            mod.update_control_presence(self.reg,state,'ABC123',{'herd':herd,'tailscale':tail},t)
        update(1000); update(1060,tail='unknown'); update(1120,tail='present')
        self.assertNotIn('herd_attempts',state['ABC123']); self.assertEqual(state['ABC123']['tailscale_attempts'],2)
        self.assertEqual((state['ABC123']['attempts'],state['ABC123']['next_after'],state['ABC123']['other']),(7,777,'keep'))
        update(1180); update(1240)
        self.assertNotIn('tailscale_attempts',state['ABC123'])
        self.assertNotIn('tailscale_present_since',state['ABC123'])
    def test_control_presence_interruption_clock_rollback_and_gap(self):
        for interruption in ('absent','unknown','offline','rollback','gap'):
            state={'ABC123':{'herd_attempts':3,'herd_next_after':9000}}
            def apply(value,t): mod.update_control_presence(self.reg,state,'ABC123',{'herd':value},t)
            apply('present',1000); apply('present',1060)
            if interruption in ('absent','unknown'): apply(interruption,1070); apply('present',1120)
            elif interruption=='offline': mod.update_control_presence(self.reg,state,'ABC123',{},1070); apply('present',1120)
            elif interruption=='rollback': apply('present',900); apply('present',960)
            else: apply('present',1160)
            self.assertEqual(state['ABC123']['herd_attempts'],3,interruption)
        state={'ABC123':{'herd_attempts':3,'herd_present_since':float('nan'),'herd_present_last':1000}}
        mod.update_control_presence(self.reg,state,'ABC123',{'herd':'present'},1060)
        self.assertEqual(state['ABC123']['herd_present_since'],1060)
    def test_leased_tick_breaks_persisted_control_presence(self):
        state={'ABC123':{'herd_attempts':3,'herd_next_after':9999,'herd_present_since':1000,'herd_present_last':1060}}
        mod.save_recovery_state(self.reg,state)
        with self.reg.device_lock('ABC123'): lease=self.reg.claim('ABC123','other',60)
        self.run_case(FakeAdb())
        saved=json.loads((self.reg.root/'reconnect-worker-recovery.json').read_text())['devices']['ABC123']
        self.assertNotIn('herd_present_since',saved); self.assertEqual(saved['herd_attempts'],3)
        with self.reg.device_lock('ABC123'): self.reg.release('ABC123','other',lease['token'])

    def test_boot_history_survives_offline_and_lease(self):
        old={'boot_id':'00000000-0000-0000-0000-000000000001','changes':[]}
        self.reg._atomic_json(self.reg.root/'reconnect-status.json',{'devices':{'Phone':{'boot_watch':old}}})
        with self.reg.device_lock('ABC123'): lease=self.reg.claim('ABC123','other',60)
        self.assertEqual(self.run_case(FakeAdb())['boot_watch'],old)
        with self.reg.device_lock('ABC123'): self.reg.release('ABC123','other',lease['token'])
        class Boot:
            def shell(self,t,args):
                return {('cat','/proc/sys/kernel/random/boot_id'):b'00000000-0000-0000-0000-000000000002',('cat','/proc/uptime'):b'514.42 234.0',('getprop','ro.boot.bootreason'):b'reboot,userrequested'}[tuple(args)]
        item={}; mod.boot_watch(self.reg,Boot(),self.ident,'t',item,old)
        self.assertEqual(item['boot_watch']['uptime_seconds'],514.42); self.assertEqual(len(item['boot_watch']['changes']),1)
        self.assertEqual(item['boot_watch']['changes'][0]['previous_boot_id'],old['boot_id'])

if __name__=='__main__': unittest.main()
