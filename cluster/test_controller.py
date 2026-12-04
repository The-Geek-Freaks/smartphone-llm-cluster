import sys
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent))
import controller as c

class FakeAdapter:
    def __init__(self): self.events=[]; self.claimed=[]; self.fail=None; self.plan=None
    def claim_all(self, ids):
        self.events.append(('claim',ids))
        for node in ids:
            if self.fail=='partial' and self.claimed:
                self.claimed.clear(); raise RuntimeError('busy')
            self.claimed.append(node)
    def verify(self,p):
        self.events.append(('verify',))
        if self.fail=='verify': raise RuntimeError('identity')
    def save_state(self,state,plan,error): self.events.append(('state',state)); self.plan=plan
    def stop_and_confirm(self,p):
        self.events.append(('stop',))
        if self.fail=='stop': raise TimeoutError('unknown stop')
    def start_and_confirm(self,p):
        self.events.append(('start',))
        if self.fail=='start': raise TimeoutError('unknown start')
    def release_all(self): self.events.append(('release',)); self.claimed.clear()
    def load_active_plan(self): return self.plan
    def recover_stopped(self): return False

class ClusterTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # The planner is tested against a real model file; it is 100 MB and not part of the repository.
        path=Path(__file__).parent.parent/'models/SmolLM2-135M-Instruct-Q4_K_M.gguf'
        if not path.is_file(): raise unittest.SkipTest('models/SmolLM2-135M-Instruct-Q4_K_M.gguf is missing, see models/README.md')
        cls.model=c.inspect_gguf(path)
        cls.nodes=[{'id':'Pixel9Pro','eligible':True,'available_bytes':5*2**30,'rpc':'192.168.1.102:50052'},
                   {'id':'Blackview','eligible':True,'available_bytes':5*2**30}]
    def makeplan(self): return c.plan(self.model,'Blackview',self.nodes,512)
    def test_shared_node_budget_matches_plan_assignments(self):
        plan=self.makeplan()
        for assignment,node in zip(plan['assignments'],[self.nodes[1],self.nodes[0]]):
            self.assertEqual(assignment['budget_bytes'],c.node_budget_bytes(node['available_bytes'],assignment['role']=='coordinator'))
    def test_real_model_and_split(self):
        self.assertEqual(self.model['layers'],30)
        self.assertEqual(self.model['sha256'],'2e8040ceae7815abe0dcb3540b9995eaa1fa0d2ca9e797d0a635ae4433c68c2d')
        p=self.makeplan(); a=p['assignments']; self.assertEqual(a[0]['layer_start'],0)
        self.assertEqual(a[0]['layer_end_exclusive'],a[1]['layer_start'])
        self.assertEqual(a[1]['layer_end_exclusive'],30)
        self.assertGreater(a[0]['planned_layers'],0); self.assertGreater(a[1]['planned_layers'],0)
        self.assertEqual(p['ngl'],a[1]['planned_layers']); self.assertEqual(p['ts'],str(p['ngl']+1))
    def test_three_node_split_and_untrusted_address_rejected(self):
        third={'id':'Flip4','eligible':True,'available_bytes':4*2**30,'rpc':'100.64.0.101:62052'}
        p=c.plan(self.model,'Blackview',self.nodes+[third],512)
        self.assertEqual([x['device_id'] for x in p['assignments']],['Blackview','Flip4','Pixel9Pro'])
        self.assertEqual(sum(x['planned_layers'] for x in p['assignments']),30)
        self.assertEqual(sum(map(int,p['ts'].split(','))),p['ngl']+1)
        self.assertIn('100.64.0.101:62052',p['rpc'])
        third['rpc']='8.8.8.8:50052'
        with self.assertRaises(c.PlanError): c.plan(self.model,'Blackview',self.nodes+[third],512)
    def test_unknown_or_insufficient_memory_rejected(self):
        ns=[dict(x) for x in self.nodes]; ns[0]['available_bytes']=None
        with self.assertRaises(c.PlanError): c.plan(self.model,'Blackview',ns,512)
        ns[0]['available_bytes']=1
        with self.assertRaises(c.PlanError): c.plan(self.model,'Blackview',ns,512)
    def test_explicit_counts_follow_execution_order_and_budget(self):
        third={'id':'Flip4','eligible':True,'available_bytes':4*2**30,'rpc':'100.64.0.101:62052'}
        p=c.plan(self.model,'Blackview',self.nodes+[third],512,
                 {'Pixel9Pro':12,'Blackview':10,'Flip4':8})
        a=p['assignments']
        self.assertEqual([(x['device_id'],x['layer_start'],x['layer_end_exclusive']) for x in a],
                         [('Blackview',0,10),('Flip4',10,18),('Pixel9Pro',18,30)])
        self.assertEqual((p['ngl'],p['ts']),(20,'8,13'))
        self.assertEqual(a[0]['estimated_bytes'],sum(self.model['layer_bytes'][:10])+10*512*self.model['kv_bytes_per_token_layer']+self.model['other_bytes'])
        self.assertEqual(a[1]['estimated_bytes'],sum(self.model['layer_bytes'][10:18])+8*512*self.model['kv_bytes_per_token_layer'])
    def test_native_output_slot_is_added_only_to_last_remote_ts(self):
        model={'layers':25,'layer_bytes':[1]*25,'other_bytes':1,'kv_bytes_per_token_layer':0}
        nodes=[{'id':'c','eligible':True,'available_bytes':4*2**30}]
        for index in range(8): nodes.append({'id':f'w{index+1}','eligible':True,'available_bytes':4*2**30,'rpc':f'192.168.1.{index+2}:50052'})
        counts={'c':1,**{f'w{i+1}':v for i,v in enumerate([3,4,2,4,1,5,3,2])}}
        plan=c.plan(model,'c',nodes,128,counts)
        self.assertEqual([item['planned_layers'] for item in plan['assignments'][1:]],[3,4,2,4,1,5,3,2])
        self.assertEqual(plan['ngl'],24); self.assertEqual(plan['ts'],'3,4,2,4,1,5,3,3')
    def test_explicit_counts_reject_invalid_values_and_sum(self):
        for counts,code in [([], 'invalid_layer_counts'), ({}, 'invalid_layer_counts'),
                            ({'Blackview':1}, 'invalid_layer_counts'),
                            ({'Blackview':1,'Pixel9Pro':29,'extra':1}, 'invalid_layer_counts'),
                            ({'Blackview':True,'Pixel9Pro':29}, 'invalid_layer_counts'),
                            ({'Blackview':0,'Pixel9Pro':30}, 'invalid_layer_counts'),
                            ({'Blackview':1.0,'Pixel9Pro':29}, 'invalid_layer_counts'),
                            ({'Blackview':1,'Pixel9Pro':28}, 'layer_count_sum_mismatch')]:
            with self.subTest(counts=counts), self.assertRaisesRegex(c.PlanError,'^'+code+'$'):
                c.plan(self.model,'Blackview',self.nodes,512,counts)
        with self.assertRaisesRegex(c.PlanError,'^layer_count_sum_mismatch$'):
            c.plan(self.model,'Blackview',[self.nodes[1]],512,{'Blackview':29})
        p=c.plan(self.model,'Blackview',[self.nodes[1]],512,{'Blackview':30})
        self.assertEqual((p['ngl'],p['ts']),(0,''))
    def test_explicit_counts_cannot_bypass_budget_or_validation(self):
        model={'layers':2,'layer_bytes':[10,20], 'other_bytes':100,
               'kv_bytes_per_token_layer':0}
        nodes=[{'id':'a','eligible':True,'available_bytes':int((c.RESERVE+109)/0.6)},
               {'id':'b','eligible':True,'available_bytes':4*2**30,'rpc':'192.168.1.2:50052'}]
        with self.assertRaisesRegex(c.PlanError,'^insufficient_per_node_memory$'):
            c.plan(model,'a',nodes,128,{'a':1,'b':1})
        nodes[0]['available_bytes']=4*2**30; nodes[1]['rpc']='8.8.8.8:50052'
        with self.assertRaisesRegex(c.PlanError,'^invalid_rpc:b$'):
            c.plan(model,'a',nodes,128,{'a':1,'b':1})
        nodes[1]['rpc']='192.168.1.2:50052'; nodes[1]['eligible']=False
        with self.assertRaisesRegex(c.PlanError,'^node_not_eligible:b$'):
            c.plan(model,'a',nodes,128,{'a':1,'b':1})
    def test_partial_claim_never_starts(self):
        a=FakeAdapter(); a.fail='partial'
        with self.assertRaises(RuntimeError): c.Controller(a).start(self.makeplan())
        self.assertEqual(a.claimed,[]); self.assertEqual(a.events,[('claim',['Blackview','Pixel9Pro'])])
    def test_verify_failure_releases_before_mutation(self):
        a=FakeAdapter(); a.fail='verify'
        with self.assertRaises(RuntimeError): c.Controller(a).start(self.makeplan())
        self.assertEqual(a.claimed,[]); self.assertNotIn(('stop',),a.events)
    def test_uncertain_stop_or_start_retains_claims(self):
        for failure in ('stop','start'):
            a=FakeAdapter(); a.fail=failure
            with self.assertRaises(TimeoutError): c.Controller(a).start(self.makeplan())
            self.assertEqual(a.claimed,['Blackview','Pixel9Pro']); self.assertIn(('state','uncertain'),a.events)
            self.assertNotIn(('release',),a.events)
    def test_success_and_confirmed_stop_order(self):
        a=FakeAdapter(); ctrl=c.Controller(a); p=self.makeplan(); ctrl.start(p)
        self.assertEqual(a.events[:5],[('claim',['Blackview','Pixel9Pro']),('verify',),('state','starting'),('stop',),('start',)])
        self.assertTrue(a.claimed); ctrl.stop(); self.assertEqual(a.claimed,[])
        self.assertEqual(a.events[-3:],[('stop',),('state','stopped'),('release',)])
    def test_recover_stopped_only_releases_after_adapter_reconciliation(self):
        a=FakeAdapter(); a.claimed=['Pixel9Pro']; a.plan=self.makeplan()
        def recover():
            a.events.append(('reconcile',))
            a.release_all()
            return True
        a.recover_stopped=recover
        self.assertEqual(c.Controller(a).stop(),{'state':'stopped'})
        self.assertEqual(a.events,[('reconcile',),('release',)])
        self.assertFalse(a.claimed)
    def test_recovery_failure_preserves_claims(self):
        a=FakeAdapter(); a.claimed=['Pixel9Pro']
        def recover(): raise RuntimeError('identity or idle unconfirmed')
        a.recover_stopped=recover
        with self.assertRaises(RuntimeError): c.Controller(a).stop()
        self.assertEqual(a.claimed,['Pixel9Pro']); self.assertEqual(a.events,[])
    def test_stop_failure_pins(self):
        a=FakeAdapter(); ctrl=c.Controller(a); ctrl.start(self.makeplan()); a.fail='stop'
        with self.assertRaises(TimeoutError): ctrl.stop()
        self.assertTrue(a.claimed); self.assertEqual(a.events[-1],('state','uncertain'))

if __name__=='__main__': unittest.main()
