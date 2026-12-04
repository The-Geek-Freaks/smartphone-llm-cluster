import pathlib, xml.etree.ElementTree as ET
p = pathlib.Path(__file__).resolve().parents[1] / 'app/src/main'
a = '{http://schemas.android.com/apk/res/android}'
m = ET.parse(p / 'AndroidManifest.xml').getroot()
services = {s.get(a+'name'): s for s in m.find('application').findall('service')}
for name, permission in [('.ControlCommandService','android.permission.DUMP'),('.HerdAccessibilityService','android.permission.BIND_ACCESSIBILITY_SERVICE'),('.BleHeartbeatService','android.permission.DUMP')]:
    s=services[name]
    assert s.get(a+'exported') == 'true' and s.get(a+'permission') == permission
assert all(x.get(a+'name') != 'android.permission.INTERNET' for x in m.findall('uses-permission'))
share = next(x for x in m.find('application').findall('activity') if x.get(a+'name') == '.ArchiveShareActivity')
assert share.get(a+'exported') == 'true'
actions = {i.get(a+'name') for f in share.findall('intent-filter') for i in f.findall('action')}
assert actions == {'android.intent.action.SEND','android.intent.action.SEND_MULTIPLE'}
assert all(x.get(a+'mimeType') == '*/*' for f in share.findall('intent-filter') for x in f.findall('data'))
config=ET.parse(p/'res/xml/accessibility_service.xml').getroot()
for attr in ('canRetrieveWindowContent','canPerformGestures','canTakeScreenshot'):
    assert config.get(a+attr) == 'true'
print('manifest_check passed: exported service permissions, capabilities, no INTERNET')

