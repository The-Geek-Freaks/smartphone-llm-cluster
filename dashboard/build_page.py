"""Build static/index.html from the untouched design in design-v3-source/.

The design file stays byte-identical to what was delivered. Everything this
project adds is applied here as a short list of anchored replacements, so a
newer design drop either builds cleanly or fails loudly at the anchor that
moved. Run: python3 -B build_page.py
"""
import hashlib
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SOURCE = HERE / 'design-v3-source' / 'index.html'
TARGET = HERE / 'static' / 'index.html'

ROW = ('<div style="display: flex; align-items: center; justify-content: space-between; gap: 12px; height: 44px; border-top: 1px solid #1B2230">\n'
       '<div style="min-width: 0; display: flex; flex-direction: column"><span style="font-size: 13px; line-height: 18px; color: #EEF2F8">%s</span>'
       '<span style="font-size: 12px; line-height: 16px; color: #8E9AB0">%s</span></div>\n'
       '<span style="flex-shrink: 0; font-family: JetBrains Mono, ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-size: 12px; line-height: 16px; color: %s">%s</span>\n'
       '</div>\n')

TILE_OPEN = ('<div style="flex: 1 1 156px; box-sizing: border-box; min-width: 0; padding: 16px 18px; border-radius: 16px; background: #11161F; border: 1px solid #1E2634; '
             'box-shadow: inset 0 1px 0 rgba(255,255,255,0.03); display: flex; flex-direction: column; gap: 10px">\n')
TILE_HEAD = '<div style="display: flex; justify-content: space-between; gap: 8px; font-size: 12px; line-height: 16px; color: #8E9AB0"><span>%s</span><span style="font-variant-numeric: tabular-nums">{{ kpi.%s }} GB</span></div>\n'
STORE_TILE_HEAD = TILE_OPEN + TILE_HEAD % ('Speicher-Pool', 'total')
RAM_TILE = (TILE_OPEN + TILE_HEAD % ('RAM für Modelle', 'ramTotal')
            + '<div style="display: flex; align-items: baseline; gap: 8px">\n'
            '<span style="font-family: Space Grotesk, Inter, system-ui, sans-serif; font-size: 34px; line-height: 36px; font-weight: 600; letter-spacing: -0.02em; font-variant-numeric: tabular-nums">{{ kpi.ramFree }}</span>\n'
            '<span style="font-size: 13px; line-height: 18px; color: #A7B1C2">GB frei</span>\n'
            '</div>\n'
            '<div style="font-size: 12px; line-height: 16px; color: #A7B1C2; white-space: nowrap; overflow: hidden; text-overflow: ellipsis">{{ kpi.ramFoot }}</div>\n'
            '</div>\n\n')

PATCHES = [
    # 1 Real backend instead of the built-in sample data. The design merges this object over its defaults.
    ('<script>\nwindow.CLUSTER_DASHBOARD = Object.assign({',
     '<script>window.CLUSTER_DASHBOARD = { mock: false };</script>\n<script>\nwindow.CLUSTER_DASHBOARD = Object.assign({'),
    # 2 Link types come from the backend, one row per transport, with its real state.
    (ROW % ('WLAN-Direct', 'Daten und Tensoren', '#C9D1DE', '{{ comm.wlan }} Strecken')
     + ROW % ('USB-C', 'Nachbarn im Rack', '#C9D1DE', '{{ comm.usb }} Strecken')
     + ROW % ('Bluetooth LE', 'Erkennen und Aufwecken', '#C9D1DE', '{{ comm.ble }} Funker'),
     '<sc-for list="{{ comm.rows }}" as="k" hint-placeholder-count="5">\n' + ROW % ('{{ k.name }}', '{{ k.role }}', '{{ k.fg }}', '{{ k.value }}') + '</sc-for>\n'),
    # 3 The model card also states how much memory is free for a model right now.
    ('<div style="font-size: 12px; line-height: 16px; color: #8E9AB0">Modelle über mehrere Geräte teilen oder auf einem Gerät einzeln betreiben</div>',
     '<div style="font-size: 12px; line-height: 16px; color: #8E9AB0">{{ llmSub }}</div>'),
    # 4 The earlier dashboard stays reachable.
    ('<span>{{ footNote }}</span>\n',
     '<span>{{ footNote }} · <a href="/classic" style="color: #A7B1C2">Klassische Ansicht</a></span>\n'),
    # 5 Device names here are longer than the design's "p-01"; give the two list columns room.
    ('<span style="width: 36px; font-family: JetBrains Mono, ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-size: 12px; line-height: 16px; color: #C9D1DE">{{ r.id }}</span>',
     '<span title="{{ r.id }}" style="width: 88px; flex-shrink: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-family: JetBrains Mono, ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-size: 12px; line-height: 16px; color: #C9D1DE">{{ r.id }}</span>', 2),
    # 7 Free memory for models gets its own tile in the top row, before the storage tile, in the design's own tile markup.
    (STORE_TILE_HEAD,
     RAM_TILE + STORE_TILE_HEAD),
    # 8 With the extra tile the top row has seven: the wide first tile gives up some width so they stay in one row at 1440 px.
    ('flex: 2.2 1 400px', 'flex: 2.2 1 330px'),
    # 9 The chip on a rack card says "heiß" only for heat; a clock that is capped for another reason (dark screen) reads "Takt".
    ("else if (n.throttled) { tag = 'heiß'; tagBg = 'rgba(255,177,92,0.16)'; tagFg = HOT; }",
     "else if (n.throttled) { tag = n.hot === false ? 'Takt' : 'heiß'; tagBg = 'rgba(255,177,92,0.16)'; tagFg = HOT; }"),
    # 10 A long phone name next to a chip is cut with an ellipsis instead of wrapping over the line below.
    ('font-size: 12px; line-height: 18px; color: #EEF2F8">{{ n.id }}</span>\n<sc-if value="{{ n.tag }}" hint-placeholder-val="{{ false }}"><span style="padding: 0 6px;',
     'font-size: 12px; line-height: 18px; color: #EEF2F8; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap" title="{{ n.id }}">{{ n.id }}</span>\n'
     '<sc-if value="{{ n.tag }}" hint-placeholder-val="{{ false }}"><span style="flex-shrink: 0; white-space: nowrap; padding: 0 6px;'),
    # 11 A service row states the memory its copies use (measured on the phones); the design's CPU figure is not measured.
    ("stat: c.running ? 'CPU ' + Math.round(c.cpu) + ' %' : 'gestoppt',",
     "stat: c.running ? (c.ramMb ? Math.round(c.ramMb) + ' MB' : 'läuft') : (c.busy || 'gestoppt'),"),
    # 12 A service on many phones names two and counts the rest, so the name column keeps its room.
    ("      image: c.image,\n      host: hostsText(c.hosts),",
     "      image: c.image,\n      host: hostsText(c.hosts.length > 2 ? c.hosts.slice(0, 2).concat('+' + (c.hosts.length - 2)) : c.hosts),"),
    # 13 The service table and the service detail have no measured CPU figure; a dash says so instead of "0 %".
    ("cpu: c.running ? Math.round(c.cpu) + ' %' : '–',", "cpu: '–',", 2),
    # 14 The address of a service is the one its copies really answer on; the design's sample host name is never shown.
    ("addr: c.address || (c.port ? 'hosentasche-01.local:' + c.port : 'kein Port offen'),", "addr: c.address || 'kein Port offen',"),
    # 6 Live adapter: polling, chat stream, console, and real values in place of derived ones.
    ('</body>\n</html>', '<script src="/live.js"></script>\n</body>\n</html>'),
]


def build(source_text):
    text = source_text.replace('\r\n', '\n')
    for number, (old, new, *expected) in enumerate(PATCHES, 1):
        found = text.count(old)
        wanted = expected[0] if expected else 1
        if found != wanted:
            raise SystemExit(f'patch {number}: anchor found {found} times, expected {wanted}')
        text = text.replace(old, new)
    return text


def main():
    raw = SOURCE.read_bytes()
    built = build(raw.decode('utf-8')).encode('utf-8')
    TARGET.write_bytes(built)
    print('source', hashlib.sha256(raw).hexdigest())
    print('built ', hashlib.sha256(built).hexdigest(), len(built), 'bytes ->', TARGET)


if __name__ == '__main__':
    sys.exit(main())
