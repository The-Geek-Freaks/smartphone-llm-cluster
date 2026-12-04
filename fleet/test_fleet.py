import contextlib, io, multiprocessing, tempfile, unittest
from pathlib import Path
from unittest import mock
import adb, fleet
from registry import Registry, valid_serial

def acquire(path, serial, queue):
    with Registry(path).device_lock(serial): queue.put(serial)

class Tests(unittest.TestCase):
    def test_serial(self):
        for x in ('-x','a;reboot','a b','../x',''):
            with self.assertRaises(ValueError): valid_serial(x)
        self.assertEqual(valid_serial('192.168.1.1:5555'),'192.168.1.1:5555')
    def test_unknown(self):
        with tempfile.TemporaryDirectory() as d, contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(fleet.main(['--registry',str(Path(d)/'reg.json'),'status','unknown']),1)
    def test_adb_failure(self):
        with mock.patch('adb.subprocess.run',return_value=mock.Mock(returncode=1,stderr=b'failure',stdout=b'')):
            with self.assertRaisesRegex(adb.AdbError,'failure'): adb.Adb().run(['devices'])
    def test_screenshot_bytes(self):
        import struct, zlib
        def chunk(kind, payload): return struct.pack('>I',len(payload))+kind+payload+struct.pack('>I',zlib.crc32(kind+payload)&0xffffffff)
        data=b'\x89PNG\r\n\x1a\n'+chunk(b'IHDR',struct.pack('>IIBBBBB',1,1,8,2,0,0,0))+chunk(b'IDAT',zlib.compress(b'\x00\x00\x00\x00'))+chunk(b'IEND',b'')
        with tempfile.TemporaryDirectory() as d:
            target=Path(d)/'a.png'
            fleet.execute(mock.Mock(command='screenshot',output=str(target)), mock.Mock(run=mock.Mock(return_value=data)), 'device1')
            self.assertEqual(target.read_bytes(),data)
            with self.assertRaises(ValueError): fleet.validate_png(data[:-1])
            with self.assertRaises(ValueError): fleet.validate_png(data[:8])
    def test_control_correlation_and_error(self):
        import json
        request='a'*32; device=mock.Mock(timeout=30); device.shell.return_value=b'Starting service'
        device.run.side_effect=[json.dumps({'request_id':'old','action':'tap','status':'ok'}).encode(),json.dumps({'request_id':request,'action':'back','status':'ok'}).encode(),json.dumps({'request_id':request,'action':'tap','status':'ok'}).encode()]
        with mock.patch('uuid.uuid4',return_value=mock.Mock(hex=request)), mock.patch('time.sleep'):
            self.assertEqual(fleet.execute(mock.Mock(command='control-tap',x=1,y=2),device,'abc')['request_id'],request)
        device.run.side_effect=None; device.run.return_value=json.dumps({'request_id':request,'action':'tap','status':'error','error_code':'accessibility_not_enabled'}).encode()
        with mock.patch('uuid.uuid4',return_value=mock.Mock(hex=request)), self.assertRaisesRegex(adb.AdbError,'accessibility_not_enabled'):
            fleet.execute(mock.Mock(command='control-tap',x=1,y=2),device,'abc')
    def test_control_timeout_and_unsupported(self):
        import json
        device=mock.Mock(timeout=30); device.shell.return_value=b'Starting service'; device.run.return_value=json.dumps({'request_id':'old','action':'tap','status':'ok'}).encode()
        with mock.patch('time.monotonic',side_effect=[0,0,0,0,0,11]), mock.patch('time.sleep'), self.assertRaisesRegex(adb.AdbError,'matching terminal'):
            fleet.execute(mock.Mock(command='control-tap',x=1,y=2),device,'abc')
        self.assertEqual(device.timeout,30)
        with self.assertRaises(ValueError): fleet.accessibility_control(mock.Mock(command='control-shell'),device,'abc')
        with self.assertRaises(ValueError): fleet.execute(mock.Mock(command='control-swipe',x1=0,y1=0,x2=1,y2=1,duration_ms=10001),device,'abc')
    def test_control_screenshot_path_and_png(self):
        import json, struct, zlib
        def chunk(k,p): return struct.pack('>I',len(p))+k+p+struct.pack('>I',zlib.crc32(k+p)&0xffffffff)
        png=b'\x89PNG\r\n\x1a\n'+chunk(b'IHDR',struct.pack('>IIBBBBB',1,1,8,2,0,0,0))+chunk(b'IDAT',zlib.compress(b'\x00\x00\x00\x00'))+chunk(b'IEND',b'')
        request='b'*32; device=mock.Mock(timeout=30); device.shell.return_value=b'Starting service'
        result={'request_id':request,'action':'screenshot','status':'ok','image_file':f'control/{request}.png'}
        with tempfile.TemporaryDirectory() as d, mock.patch('uuid.uuid4',return_value=mock.Mock(hex=request)):
            device.run.side_effect=[json.dumps(result).encode(),png]
            out=Path(d)/'screen.png'; fleet.execute(mock.Mock(command='control-screenshot',output=str(out)),device,'abc'); self.assertEqual(out.read_bytes(),png)
            result['image_file']='../../outside'; device.run.side_effect=[json.dumps(result).encode()]
            with self.assertRaisesRegex(adb.AdbError,'path mismatch'): fleet.execute(mock.Mock(command='control-screenshot',output=str(out)),device,'abc')
    def test_shell_quotes(self):
        transport=adb.Adb()
        with mock.patch.object(transport,'run',return_value=b'') as run:
            transport.shell('serial1',['echo','hello; reboot'])
            self.assertEqual(run.call_args.args[0],['shell',"echo 'hello; reboot'"])
    def test_locks(self):
        with tempfile.TemporaryDirectory() as d:
            path=str(Path(d)/'reg.json'); r=Registry(path); q=multiprocessing.Queue()
            with r.device_lock('same'):
                same=multiprocessing.Process(target=acquire,args=(path,'same',q)); same.start()
                other=multiprocessing.Process(target=acquire,args=(path,'other',q)); other.start()
                self.assertEqual(q.get(timeout=5),'other'); other.join(5); self.assertEqual(other.exitcode,0)
                self.assertTrue(same.is_alive())
            self.assertEqual(q.get(timeout=5),'same'); same.join(5); self.assertEqual(same.exitcode,0)
    def test_duplicate_serial(self):
        with tempfile.TemporaryDirectory() as d:
            r=Registry(Path(d)/'reg.json'); r.update('Pixel9Pro','abc')
            with self.assertRaises(ValueError): r.update('Flip4','abc')
    def test_interrupted_claim(self):
        with tempfile.TemporaryDirectory() as d:
            r=Registry(Path(d)/'reg.json')
            with mock.patch('registry.json.dump',side_effect=OSError('disk error')):
                with self.assertRaises(OSError): r.claim('abc','hermes',60)
            self.assertFalse(r.lease_path('abc').exists())
            self.assertEqual(list((Path(d)/'leases').iterdir()),[])
            self.assertEqual(r.claim('abc','hermes',60)['actor'],'hermes')
    def test_journal_failure_does_not_change_action_result(self):
        with tempfile.TemporaryDirectory() as d, contextlib.redirect_stderr(io.StringIO()) as err, contextlib.redirect_stdout(io.StringIO()):
            path=str(Path(d)/'reg.json'); Registry(path).bind('Pixel9Pro','abc',{'serial':'physical1','model':'Pixel'})
            with mock.patch.object(fleet,'physical_identity',return_value={'serial':'physical1','model':'Pixel'}), mock.patch.object(fleet,'execute',return_value={'result':'accepted'}), mock.patch.object(Registry,'journal',side_effect=OSError('disk full')):
                self.assertEqual(fleet.main(['--registry',path,'screen-on','Pixel9Pro']),0)
            self.assertIn('action completed',err.getvalue())
    def test_wrong_connected_target_never_executes(self):
        with tempfile.TemporaryDirectory() as d, contextlib.redirect_stderr(io.StringIO()) as err:
            path=str(Path(d)/'reg.json'); Registry(path).bind('Pixel9Pro','192.168.1.1:5555',{'serial':'physical1','model':'Pixel'})
            with mock.patch.object(fleet,'physical_identity',return_value={'serial':'different','model':'Pixel'}), mock.patch.object(fleet,'execute') as execute:
                self.assertEqual(fleet.main(['--registry',path,'screen-on','Pixel9Pro']),1)
                execute.assert_not_called()
            self.assertIn('does not match',err.getvalue())
    def test_journal_rotation(self):
        with tempfile.TemporaryDirectory() as d:
            r=Registry(Path(d)/'reg.json'); journal=Path(d)/'journal.jsonl'
            journal.write_bytes(b'x'*(5*1024*1024))
            r.journal('codex','Pixel9Pro','tap','accepted')
            self.assertEqual((Path(d)/'journal.previous.jsonl').stat().st_size,5*1024*1024)
            self.assertIn('accepted',journal.read_text())
    def test_ui_failure_preserves_original(self):
        device=mock.Mock()
        device.shell.side_effect=[adb.AdbError('dump failed'),adb.AdbError('cleanup failed')]
        with contextlib.redirect_stderr(io.StringIO()) as err, self.assertRaisesRegex(adb.AdbError,'dump failed'):
            fleet.execute(mock.Mock(command='ui'),device,'abc')
        self.assertIn('cleanup failed',err.getvalue())
    def test_sensor_request_identity(self):
        import json
        from types import SimpleNamespace
        device=mock.Mock(timeout=30)
        device.shell.return_value=b'Starting: Intent'
        request='a'*32
        responses=[{'request_id':'old','action':'list_sensors','status':'ok'},
                   {'request_id':request,'action':'sample_sensor','status':'ok'},
                   {'request_id':request,'action':'list_sensors','status':'ok','sensors':[{'name':'test'}]}]
        device.run.side_effect=[json.dumps(x).encode() for x in responses]
        with mock.patch('uuid.uuid4',return_value=SimpleNamespace(hex=request)), mock.patch('time.sleep'):
            result=fleet.execute(mock.Mock(command='sensor-list'),device,'abc')
        self.assertEqual(result['sensors'][0]['name'],'test')
        self.assertEqual(device.run.call_count,3)
        for call in device.run.call_args_list:
            self.assertEqual(call.args,(['exec-out','run-as','com.herd.phoneagent','cat',f'files/herd/{request}.json'],'abc'))
        self.assertEqual(device.timeout,30)
    def test_sensor_stale_response_times_out(self):
        import json
        from types import SimpleNamespace
        device=mock.Mock(timeout=30)
        device.shell.return_value=b'Starting: Intent'
        device.run.return_value=json.dumps({'request_id':'old','action':'list_sensors','status':'ok'}).encode()
        with mock.patch('uuid.uuid4',return_value=SimpleNamespace(hex='a'*32)), mock.patch('time.sleep'), mock.patch('time.monotonic',side_effect=[0,0,0,0,0,16,16]):
            with self.assertRaisesRegex(adb.AdbError,'matching terminal result'):
                fleet.execute(mock.Mock(command='sensor-list'),device,'abc')
    def test_physical_rebind_and_duplicate(self):
        with tempfile.TemporaryDirectory() as d:
            r=Registry(Path(d)/'reg.json'); identity={'serial':'stable','model':'Pixel'}
            r.bind('Pixel9Pro','usb1',identity)
            with self.assertRaisesRegex(ValueError,'already enrolled'): r.bind('Flip4','192.168.1.1:5555',identity)
            with self.assertRaisesRegex(ValueError,'does not match'): r.bind('Pixel9Pro','192.168.1.1:5555',{'serial':'other','model':'Pixel'},rebind=True)
            lease=r.claim(identity['serial'],'hermes',60)
            with self.assertRaises(ValueError): r.require_lease(identity['serial'],'codex',None)
            r.require_lease(identity['serial'],'hermes',lease['token'])
            r.bind('Pixel9Pro','192.168.1.1:5555',identity,rebind=True)
            self.assertEqual(r.read()['Pixel9Pro'],'192.168.1.1:5555')
            self.assertEqual(r.device_identity('Pixel9Pro'),identity)
            with self.assertRaises(ValueError): r.require_lease(r.device_identity('Pixel9Pro')['serial'],'codex',None)
    def test_physical_identity_fallback_and_unknown(self):
        a=mock.Mock(); a.shell.side_effect=[b'unknown',b'serial-123',b'Pixel']
        self.assertEqual(fleet.physical_identity(a,'usb'),{'serial':'serial-123','model':'Pixel'})
        a.shell.side_effect=[b'',b'unknown',b'Pixel']
        with self.assertRaises(ValueError): fleet.physical_identity(a,'usb')
    def test_uncertain_lease_expiry_and_release(self):
        with tempfile.TemporaryDirectory() as d:
            r=Registry(Path(d)/'reg.json')
            with r.device_lock('abc'):
                with mock.patch('time.time', return_value=100):
                    ordinary=r.claim('abc','hermes',10)
                with mock.patch('time.time', return_value=111):
                    self.assertIsNone(r.lease('abc'))
                with mock.patch('time.time', return_value=200):
                    pinned=r.claim('abc','hermes',10)
                    with self.assertRaises(ValueError): r.mark_uncertain('abc','other',pinned['token'],'pending')
                    with self.assertRaises(ValueError): r.mark_uncertain('abc','hermes','wrong','pending')
                    r.mark_uncertain('abc','hermes',pinned['token'],'completion unknown')
                with mock.patch('time.time', return_value=1000):
                    state=r.lease('abc')
                    self.assertTrue(state['uncertain']); self.assertEqual(state['reason'],'completion unknown')
                    with self.assertRaises(ValueError): r.claim('abc','other',10)
                    with self.assertRaises(ValueError): r.require_lease('abc','other',None)
                    with self.assertRaises(ValueError): r.release('abc','hermes','wrong')
                    r.release('abc','hermes',pinned['token'])
                    self.assertIsNone(r.lease('abc'))
    def test_claim_already_pinned(self):
        with tempfile.TemporaryDirectory() as d:
            r=Registry(Path(d)/'reg.json')
            with r.device_lock('abc'), mock.patch('time.time', return_value=100):
                claimed=r.claim('abc','hermes',1,uncertain_reason='running')
            with mock.patch('time.time', return_value=999):
                self.assertEqual(r.lease('abc')['reason'],'running')
                with self.assertRaises(ValueError): r.claim('abc','other',10)
                r.release('abc','hermes',claimed['token'])
    def test_leases(self):
        with tempfile.TemporaryDirectory() as d:
            r=Registry(Path(d)/'reg.json')
            with r.device_lock('abc'):
                lease=r.claim('abc','hermes',60)
                with self.assertRaises(ValueError): r.require_lease('abc','codex',None)
                with self.assertRaises(ValueError): r.require_lease('abc','codex',lease['token'])
                r.require_lease('abc','hermes',lease['token'])
                r.release('abc','hermes',lease['token'])
                r.require_lease('abc','codex',None)
    def test_atomic_add(self):
        with tempfile.TemporaryDirectory() as d:
            r=Registry(Path(d)/'reg.json'); r.update('Extra',None,create_only=True)
            with self.assertRaises(ValueError): r.update('Extra',None,create_only=True)
    def test_protected(self):
        for package in ('com.distai.app','org.example.vpn','com.example.keyboard'):
            with self.assertRaises(ValueError): fleet.execute(mock.Mock(command='force-stop',package=package),mock.Mock(),'abc')
    def test_required_status_empty(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(adb.AdbError):
            fleet.execute(mock.Mock(command='status'),mock.Mock(shell=mock.Mock(return_value=b'')),'abc')
if __name__ == '__main__': unittest.main()



