"""Projection of the collector state onto the dashboard page contract (design v3).

The page in ../static/index.html expects the snapshot described in
../design-v3-source/HANDOFF.md. This module only reshapes what the collector and
the controller already hold. It performs no I/O and no device access.

Rule for every field: a value that was not observed is left out. The page then
shows nothing for it; nothing is estimated here and no gap becomes a zero.
"""
import datetime
import re

GIB = 1024 ** 3
LEASED = ('busy', 'uncertain', 'model_reserved')
LOW_BATTERY_PERCENT = 20
APP_RESTART_NOTE_SECONDS = 1800
SEVERE_THERMAL_STATUS = 3
HOT_ALARM_C = 45            # battery temperature from which the page warns


def clock(stamp):
    """Local wall-clock HH:MM:SS for an ISO-8601 stamp or unix seconds, '' if unusable."""
    try:
        if isinstance(stamp, bool):
            return ''
        if isinstance(stamp, (int, float)):
            moment = datetime.datetime.fromtimestamp(stamp, datetime.timezone.utc)
        else:
            moment = datetime.datetime.fromisoformat(str(stamp).replace('Z', '+00:00'))
            if moment.tzinfo is None:
                moment = moment.replace(tzinfo=datetime.timezone.utc)
        return moment.astimezone().strftime('%H:%M:%S')
    except (ValueError, TypeError, OverflowError, OSError):
        return ''


def de(value, digits=1):
    """German decimal notation for short labels."""
    return f'{value:.{digits}f}'.replace('.', ',')


def _number(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def last_known(metrics, key):
    """Last observed value, including one the collector has since marked stale."""
    item = metrics.get(key) if isinstance(metrics, dict) else None
    return _number(item.get('value')) if isinstance(item, dict) else None


def current(metrics, key):
    """Observed value only while the collector still considers it current."""
    item = metrics.get(key) if isinstance(metrics, dict) else None
    if not isinstance(item, dict) or item.get('stale'):
        return None
    return _number(item.get('value'))


def model_label(model_id):
    """('Mistral 7B Instruct v0.3', 'Q4_K_M') for 'Mistral-7B-Instruct-v0.3-Q4_K_M.gguf'."""
    stem = re.sub(r'\.gguf$', '', str(model_id), flags=re.IGNORECASE)
    match = re.search(r'[-._]((?:Q\d+(?:_[A-Z0-9]+)*)|F16|F32|BF16)$', stem)
    quant = match.group(1) if match else None
    name = stem[:match.start()] if match else stem
    return name.replace('-', ' ').replace('_', ' ').strip() or stem, quant


def clock_cap(device):
    """The phone's clock cap as the collector stored it, {} when it was not read."""
    cap = device.get('_clock_cap')
    return cap if isinstance(cap, dict) and _number(cap.get('percent')) is not None else {}


def ble_entry(ble, device_id):
    """What the Bluetooth heartbeat says about one phone, None when the heartbeat is not in use."""
    if not isinstance(ble, dict):
        return None
    heard = ble.get('heard') if isinstance(ble.get('heard'), dict) else {}
    entry = {'sending': device_id in (ble.get('senders') or []), 'listening': device_id in (ble.get('listeners') or []),
             'heard': heard.get(device_id) if isinstance(heard.get(device_id), dict) else None}
    return entry if entry['sending'] or entry['listening'] or entry['heard'] else None


def roles(device, assignment, copy_state=None, ble=None):
    out = []
    runtime = device.get('runtime') or {}
    holds = device.get('_holds') if isinstance(device.get('_holds'), list) else []
    if copy_state:
        out.append({'ready': 'Modellkopie', 'uncertain': 'Modellkopie unklar'}.get(copy_state, 'Modellkopie startet'))
    elif assignment:
        out.append('Koordinator' if assignment.get('role') == 'coordinator' else 'LLM-Schichten')
    elif 'battery' in holds:
        out.append('Akkuschutz')
    elif runtime.get('worker_ready') is True and 'solo' not in holds:
        out.append('bereit')
    reservation = device.get('reservation') or {}
    if reservation.get('state') == 'busy':
        out.append('Sicherung' if 'preservation' in str(reservation.get('owner') or '') else 'reserviert')
    elif reservation.get('state') == 'uncertain' and not copy_state:
        out.append('Reservierung offen')
    guard = device.get('thermal_guard') or {}
    if guard.get('role') == 'worker_only':
        out.append('nur Worker')
    cap = clock_cap(device)
    if cap.get('capped') is True:
        out.append('gedrosselt · Takt ' + str(int(cap['percent'])) + ' %')
    front = device.get('_front') if isinstance(device.get('_front'), dict) else None
    if front and runtime.get('worker_ready') is True:
        # Android slows the cluster app down unless the screen is on and the app is in front.
        if front.get('awake') is False:
            out.append('Bildschirm aus · gebremst')
        elif front.get('app_in_front') is False:
            out.append('App nicht vorne · gebremst')
    if isinstance(ble, dict):
        if (ble.get('heard') or {}).get('fresh'):
            out.append('Bluetooth: gehört')
        elif ble.get('sending'):
            out.append('Bluetooth: sendet')
        if ble.get('listening'):
            out.append('Bluetooth: hört mit')
    return out


def nominal_gb(total_bytes):
    """The memory size a phone is sold with: the next common size above what the kernel reports."""
    if not total_bytes:
        return None
    return next((size for size in (1, 2, 3, 4, 6, 8, 12, 16, 24, 32, 64) if size * GIB >= total_bytes), None)


def node(device, assignment, solo_ids, history=None, copy_state=None, label=None, ble=None):
    metrics = device.get('metrics') or {}
    status = device.get('_status_info') or {}
    out = {'id': device['id'], 'model': device.get('display_name') or device['id']}
    total = last_known(metrics, 'memory_total_bytes')
    available = last_known(metrics, 'memory_available_bytes')
    if total:
        out['ramGb'] = round(total / GIB, 1)
        if available is not None:
            out['ramUsed'] = round(min(1.0, max(0.0, (total - available) / total)), 4)
            out['ramFreeGb'] = round(available / GIB, 2)
    if isinstance(label, dict) and label.get('label'):
        # The operator's name for the phone; the page shows it instead of the registry id.
        out['label'] = label['label']
        size = nominal_gb(total)
        out['model'] = ' · '.join(x for x in (label.get('brand'), str(size) + ' GB' if size else None) if x) or out['model']
    cpu = last_known(metrics, 'cpu_percent')
    if cpu is not None:
        out['cpu'] = round(cpu, 1)
    cores = device.get('_core_percent')
    if isinstance(cores, list) and cores and all(_number(x) is not None for x in cores):
        out['cores'] = [round(x, 1) for x in cores]
    temperature = last_known(metrics, 'temperature_c')
    if temperature is not None:
        out['tempC'] = round(temperature, 1)
    battery = last_known(metrics, 'battery_percent')
    if battery is not None:
        out['battery'] = battery
    if isinstance(status.get('charging'), bool):
        out['charging'] = status['charging']
    watt = _number(device.get('_watt'))
    if watt is not None:
        out['watt'] = round(watt, 2)
    storage_total = last_known(metrics, 'storage_total_bytes')
    storage_used = last_known(metrics, 'storage_used_bytes')
    if storage_total:
        out['shareGb'] = round(storage_total / GIB)
        if storage_used is not None:
            out['shareUsed'] = round(min(1.0, max(0.0, storage_used / storage_total)), 4)
    thermal = current(metrics, 'thermal_status')
    reservation = (device.get('reservation') or {}).get('state')
    out['down'] = device.get('state') not in ('online', 'thermal_hold') and reservation not in LEASED
    cap = clock_cap(device)
    # A capped clock counts as throttled as well: the Pixel halved its speed at thermal status 1 (04.12.2026).
    # 'hot' is heat alone. A phone with a dark screen caps its clock at 29 degrees as well, and the page must not call that hot.
    out['hot'] = device.get('state') == 'thermal_hold' or (thermal is not None and thermal >= SEVERE_THERMAL_STATUS)
    out['throttled'] = out['hot'] or cap.get('capped') is True
    if cap:
        out['clockPercent'] = int(cap['percent'])
    out['lowPower'] = battery is not None and battery < LOW_BATTERY_PERCENT
    out['solo'] = device['id'] in solo_ids
    out['roles'] = roles(device, assignment, copy_state, ble)
    for key in ('hist', 'heat'):
        points = (history or {}).get(key)
        if isinstance(points, list) and points:
            out[key] = points
    return out


def _active_plan(cluster, control):
    """The controller plan, only if it describes the runtime the collector observes."""
    if not isinstance(control, dict) or control.get('state') != 'active':
        return None
    plan = control.get('plan')
    model = (cluster.get('model') or {}).get('name')
    if not isinstance(plan, dict) or not model or (plan.get('model') or {}).get('id') != model:
        return None
    if plan.get('coordinator_device_id') != cluster.get('coordinator_device_id'):
        return None
    return plan


def models(cluster, control, devices=()):
    model = cluster.get('model') if isinstance(cluster, dict) else None
    if not isinstance(model, dict) or not model.get('name'):
        return []
    model_id = model['name']
    name, quant = model_label(model_id)
    profile = cluster.get('model_profile') or {}
    plan = _active_plan(cluster, control)
    observed = [a for a in cluster.get('assignments') or [] if isinstance(a, dict) and a.get('device_id')]
    hosts = [a['device_id'] for a in observed]
    entry = {'id': model_id, 'name': name, 'hosts': hosts, 'mode': 'shared' if len(hosts) > 1 else 'solo'}
    size = _number(profile.get('size_bytes')) if profile.get('model_id') == model_id else None
    layers = profile.get('layers') if profile.get('model_id') == model_id else None
    meta = [quant] if quant else []
    if size:
        meta.append(de(size / GIB) + ' GB')
    if plan:
        planned = [a for a in plan.get('assignments') or [] if isinstance(a, dict) and a.get('device_id')]
        if [a['device_id'] for a in planned] and set(a['device_id'] for a in planned) == set(hosts):
            entry['hosts'] = [a['device_id'] for a in planned]
            split = []
            for a in planned:
                start, end = a.get('layer_start'), a.get('layer_end_exclusive')
                if type(start) is int and type(end) is int and end > start >= 0:
                    split.append({'id': a['device_id'], 'from': start + 1, 'to': end, 'count': end - start})
            if len(split) == len(planned):
                entry['split'] = split
            estimates = [_number(a.get('estimated_bytes')) for a in planned]
            if all(x is not None for x in estimates):
                entry['ramGb'] = round(sum(estimates) / GIB, 2)
                entry['ramKind'] = 'plan_estimate'
        if type(plan.get('context_tokens')) is int:
            meta.append('Kontext ' + str(plan['context_tokens']))
            entry['context'] = plan['context_tokens']
        layers = (plan.get('model') or {}).get('layers', layers)
        entry['managed'] = True
        if isinstance(control.get('instance_id'), str):
            entry['instance'] = control['instance_id']
    # Resident memory of the model processes is the only measured figure; prefer it.
    resident = [_number((d.get('_rss') or {}).get('value')) for d in devices if d.get('id') in entry['hosts']]
    if resident and len(resident) == len(entry['hosts']) and all(x is not None for x in resident):
        entry['ramGb'] = round(sum(resident) / GIB, 2)
        entry['ramKind'] = 'process_rss'
    elif 'ramGb' not in entry and size:
        entry['ramGb'] = round(size / GIB, 2)
        entry['ramKind'] = 'file_size'
    if type(layers) is int and layers > 0:
        entry['layers'] = layers
    entry['meta'] = ' · '.join(meta)
    live = cluster.get('live_tokens_per_second') or {}
    past = cluster.get('last_request_tokens_per_second') or {}
    # The coordinator's token counter only advances when a request ends, so a live
    # reading of zero means "still generating", not "zero throughput".
    if (_number(live.get('value')) or 0) > 0 and not live.get('stale'):
        entry['tokPerSec'] = round(live['value'], 2)
        entry['rateKind'] = 'live'
    elif _number(past.get('value')) is not None and not past.get('stale'):
        entry['tokPerSec'] = round(past['value'], 2)
        entry['rateKind'] = 'last_request'
        entry['rateAt'] = clock(past.get('observed_at'))
    evidence = cluster.get('evidence') or {}
    entry['state'] = cluster.get('state')
    entry['confirmed'] = cluster.get('state') in ('active', 'degraded') and evidence.get('runtime_stale') is False
    return [entry]


def pool_models(pool, catalog, lb=None):
    """The model that runs as whole copies on several phones, as one entry of the page's model list."""
    if not isinstance(pool, dict) or pool.get('state') in (None, 'stopped') or not isinstance(pool.get('model_id'), str):
        return []
    model_id = pool['model_id']
    name, quant = model_label(model_id)
    members = [m for m in pool.get('members') or [] if isinstance(m, dict) and isinstance(m.get('id'), str)]
    ready = [m for m in members if m.get('state') == 'ready']
    item = next((c for c in catalog or [] if isinstance(c, dict) and c.get('id') == model_id), {})
    size = _number(item.get('size_bytes'))
    meta = [quant] if quant else []
    if size:
        meta.append(de(size / GIB) + ' GB')
    if type(pool.get('context_tokens')) is int:
        meta.append('Kontext ' + str(pool['context_tokens']))
    meta.append(str(len(ready)) + (' Kopie' if len(ready) == 1 else ' Kopien'))
    entry = {'id': model_id, 'name': name, 'hosts': [m['id'] for m in (ready or members)], 'mode': 'shared', 'kind': 'copies', 'meta': ' · '.join(meta),
             'managed': True, 'state': pool.get('state'), 'confirmed': pool.get('state') == 'active' and bool(ready)}
    if type(item.get('layers')) is int:
        entry['layers'] = item['layers']
    if type(pool.get('context_tokens')) is int:
        entry['context'] = pool['context_tokens']
    estimates = [_number(m.get('need_bytes')) for m in ready]
    if estimates and all(x is not None for x in estimates):
        entry['ramGb'] = round(sum(estimates) / GIB, 2)
        entry['ramKind'] = 'plan_estimate'
    # What the copies can deliver together: the sum of the speeds measured on each phone.
    # Shown only when every serving copy has been measured, never filled up with estimates.
    speeds = {c['id']: _number(c.get('tokPerSec')) for c in (lb or {}).get('copies') or [] if isinstance(c, dict) and c.get('measured')}
    speeds = {k: v for k, v in speeds.items() if v and k in entry['hosts']}
    if speeds:
        entry['copyRates'] = speeds
    if ready and len(speeds) == len(ready):
        entry['tokPerSec'] = round(sum(speeds.values()), 2)
        entry['rateKind'] = 'copies_sum'
    return [entry]


def library(catalog, cluster, control, fit=None, copies=None, pool=None):
    out = []
    loaded = (cluster.get('model') or {}).get('name') if isinstance(cluster, dict) else None
    control = control if isinstance(control, dict) else {}
    planned = ((control.get('plan') or {}).get('model') or {}).get('id')
    pool = pool if isinstance(pool, dict) else {}
    pooled = pool.get('model_id') if pool.get('state') not in (None, 'stopped') else None
    for item in catalog or []:
        if not isinstance(item, dict) or not isinstance(item.get('id'), str):
            continue
        name, quant = model_label(item['id'])
        meta = []
        size = _number(item.get('size_bytes'))
        if size:
            meta.append(de(size / GIB) + ' GB')
        if type(item.get('layers')) is int:
            meta.append(str(item['layers']) + ' Schichten')
        if quant:
            meta.append(quant)
        state = 'available'
        phase = None
        if item['id'] == pooled:
            state = 'loaded' if pool.get('state') in ('active', 'uncertain') else 'loading'
            phase = pool.get('state')
        elif item['id'] == loaded:
            state = 'loaded'
        elif item['id'] == planned and control.get('state') in ('claiming', 'claimed', 'starting', 'stopping'):
            state = 'loading'
            phase = control.get('state')
        entry = {'id': item['id'], 'name': name, 'meta': ' · '.join(meta), 'state': state, 'progress': 100 if state == 'loaded' else 0}
        if state == 'loading':
            entry['phase'] = phase
        advice = fit_text((fit or {}).get(item['id']))
        spread = [d for d in ((copies or {}).get(item['id']) or {}).get('devices') or [] if isinstance(d, str)]
        if len(spread) >= 2:
            advice = (advice + ' · ' if advice else '') + 'als Kopien auf ' + str(len(spread)) + ' Handys möglich'
        if advice:
            entry['fit'] = advice
        out.append(entry)
    return out


def fit_text(plan):
    """What the calculator would do with this model on the phones that are ready now."""
    if not isinstance(plan, dict):
        return None
    devices = [d for d in plan.get('devices') or [] if isinstance(d, str)]
    if plan.get('mode') == 'solo' and devices:
        rate = _number(plan.get('expected_tokens_per_second'))
        return 'passt ganz auf ' + devices[0] + (' · etwa ' + de(rate) + ' Tok/s erwartet' if rate else '')
    if plan.get('mode') == 'shared' and devices:
        counts = plan.get('layer_counts') if isinstance(plan.get('layer_counts'), dict) else {}
        return 'nur verteilt: ' + ' + '.join(d + (' ' + str(counts[d]) if d in counts else '') for d in devices)
    reason = {'insufficient_per_node_memory': 'passt gerade auf keine Kombination der bereiten Handys', 'no_coordinator': 'kein Handy kann gerade koordinieren'}
    return reason.get(plan.get('reason'))


def host_list(hosts, everyone):
    """Short host column: the page has room for a few names, not for a whole fleet."""
    if everyone and set(hosts) == set(everyone) and len(hosts) > 3:
        return ['alle ' + str(len(hosts))]
    return hosts if len(hosts) <= 2 else hosts[:2] + ['+' + str(len(hosts) - 2)]


def programs(devices):
    """Background jobs that really run for the fleet, with progress only where it is counted."""
    out = []
    enrolled = [d for d in devices if d.get('state') != 'pending']
    everyone = [d['id'] for d in enrolled]
    verified = pending = 0
    hosts = []
    for d in enrolled:
        record = d.get('preservation') or {}
        if _number(record.get('verified_files')) is None:
            continue
        hosts.append(d['id'])
        verified += record['verified_files']
        pending += record.get('pending_files') or 0
    if hosts:
        total = verified + pending
        out.append({'id': 'preservation', 'name': 'Rohsicherung', 'cmd': 'ins Archiv · stündlich',
                    'hosts': host_list(hosts, everyone), 'progress': round(100 * verified / total, 1) if total else None})
    media_hosts = [d['id'] for d in enrolled if _number((d.get('preservation') or {}).get('media_count'))]
    if media_hosts:
        open_hosts = [d['id'] for d in enrolled if (d.get('preservation') or {}).get('media_status') == 'partial']
        out.append({'id': 'media', 'name': 'Fotoarchiv-Import', 'cmd': 'Medien · laufend',
                    'hosts': host_list(open_hosts or media_hosts, everyone), 'progress': None if open_hosts else 100})
    selected = removed = 0
    cleanup_hosts = []
    for d in enrolled:
        progress = d.get('cleanup_progress') or {}
        if _number(progress.get('selected_files')) is None:
            continue
        cleanup_hosts.append(d['id'])
        selected += progress['selected_files']
        removed += progress.get('unlinked_files') or 0
    if cleanup_hosts:
        out.append({'id': 'cleanup', 'name': 'Bereinigung', 'cmd': 'geprüfte Kopien · alle 15 min',
                    'hosts': host_list(cleanup_hosts, everyone), 'progress': round(100 * removed / selected, 1) if selected else None})
    return out


def volumes(devices, catalog, solo_ids):
    """Split the used internal storage of the pool into model files and everything else."""
    sizes = {m['id']: m['size_bytes'] for m in catalog or [] if isinstance(m, dict) and isinstance(m.get('id'), str) and _number(m.get('size_bytes'))}
    used = 0
    model_bytes = 0
    holders = set()
    counted = False
    for d in devices:
        if d.get('state') not in ('online', 'thermal_hold') or d['id'] in solo_ids:
            continue
        value = last_known(d.get('metrics') or {}, 'storage_used_bytes')
        if value is None:
            continue
        counted = True
        used += value
        files = (d.get('_status_info') or {}).get('models')
        for name in files if isinstance(files, list) else []:
            if name in sizes:
                model_bytes += sizes[name]
                holders.add(d['id'])
    if not counted:
        return []
    model_bytes = min(model_bytes, used)
    out = []
    if model_bytes:
        out.append({'name': 'Modelle (GGUF)', 'gb': round(model_bytes / GIB), 'copies': len(holders)})
    out.append({'name': 'System, Apps, übrige Daten', 'gb': round((used - model_bytes) / GIB), 'copies': 1})
    return out


def _seconds_between(earlier, later):
    try:
        a, b = (datetime.datetime.fromisoformat(str(x).replace('Z', '+00:00')) for x in (earlier, later))
        return (b - a).total_seconds()
    except (ValueError, TypeError):
        return None


def _shown_name(device, labels):
    label = labels.get(device['id']) if isinstance(labels, dict) else None
    return str((label.get('label') if isinstance(label, dict) else None) or device.get('display_name') or device['id'])


def front_alerts(snapshot, labels=None, front=None):
    """A phone that could not be brought to the front (screen on, cluster app in front) and is left alone for a while."""
    out = []
    front = front if isinstance(front, dict) else {}
    for d in snapshot.get('devices') or []:
        if not isinstance(d, dict) or not isinstance(d.get('id'), str) or d.get('state') == 'pending':
            continue
        record = front.get(d['id'])
        if isinstance(record, dict) and record.get('state') == 'resting':
            out.append({'level': 'warn', 'text': _shown_name(d, labels) + ' lässt sich nicht nach vorn holen (Bildschirm oder App) – läuft gebremst',
                        'time': clock(record.get('last_attempt_at'))})
    return out


def signal_alerts(snapshot, labels=None, ble=None, busy=()):
    """A phone that carries a model and has capped its clock, and a phone that is gone over
    the WLAN while a listener still hears its Bluetooth heartbeat."""
    out = []
    heard = ble.get('heard') if isinstance(ble, dict) and isinstance(ble.get('heard'), dict) else {}
    for d in snapshot.get('devices') or []:
        if not isinstance(d, dict) or not isinstance(d.get('id'), str) or d.get('state') == 'pending':
            continue
        name = _shown_name(d, labels)
        cap = clock_cap(d)
        if cap.get('capped') is True and d['id'] in busy:
            out.append({'level': 'warn', 'text': name + ' drosselt wegen Wärme – Takt auf ' + str(int(cap['percent'])) + ' %',
                        'time': clock(cap.get('observed_at'))})
        heat = current(d.get('metrics') or {}, 'temperature_c')
        if heat is not None and heat >= HOT_ALARM_C:
            # The phones sit on their chargers all day; a battery this warm should be looked at.
            out.append({'level': 'warn', 'text': name + ' ist heiß: ' + de(heat, 0) + ' °C am Akku', 'time': ''})
        link = d.get('connectivity') if isinstance(d.get('connectivity'), dict) else {}
        entry = heard.get(d['id'])
        if d.get('state') not in ('online', 'thermal_hold') and link.get('adb') in ('unknown', 'offline') and isinstance(entry, dict) and entry.get('fresh'):
            out.append({'level': 'warn', 'text': name + ' antwortet nicht über WLAN, sendet aber noch per Bluetooth – das Gerät läuft',
                        'time': clock(ble.get('observed_at'))})
    return out


def app_alerts(snapshot, labels=None):
    """A phone that answers while its cluster app is silent, and the restart the collector sent it."""
    out = []
    labels = labels if isinstance(labels, dict) else {}
    for d in snapshot.get('devices') or []:
        if not isinstance(d, dict) or not isinstance(d.get('id'), str) or d.get('state') == 'pending':
            continue
        name = _shown_name(d, labels)
        link = d.get('connectivity') if isinstance(d.get('connectivity'), dict) else {}
        keeper = d.get('_app_keeper') if isinstance(d.get('_app_keeper'), dict) else {}
        if link.get('adb') == 'online' and link.get('distai') == 'offline':
            text = 'Cluster-App auf ' + str(name) + ' antwortet nicht'
            if keeper.get('last_result') == 'sent':
                text += ' – Neustart angestoßen'
            elif keeper.get('last_result') == 'failed':
                text += ' – Neustart fehlgeschlagen'
            out.append({'level': 'warn', 'text': text, 'time': clock(keeper.get('last_attempt_at'))})
        elif keeper.get('recovered_at'):
            age = _seconds_between(keeper['recovered_at'], snapshot.get('generated_at'))
            if age is not None and 0 <= age <= APP_RESTART_NOTE_SECONDS:
                out.append({'level': 'info', 'text': 'Cluster-App auf ' + str(name) + ' war gestoppt und wurde neu gestartet',
                            'time': clock(keeper['recovered_at'])})
    return out


def alerts(snapshot, control):
    out = []
    collector = snapshot.get('collector') or {}
    if collector.get('state') not in ('ok', None):
        out.append({'level': 'warn', 'text': 'Datensammler meldet „' + str(collector.get('state')) + '“ – Werte können veraltet sein',
                    'time': clock(collector.get('last_success_at'))})
    if isinstance(control, dict) and control.get('error'):
        out.append({'level': 'warn', 'text': 'Modellsteuerung: ' + str(control['error'])[:120], 'time': ''})
    cluster = snapshot.get('cluster') or {}
    if cluster.get('state') == 'degraded':
        out.append({'level': 'warn', 'text': 'Modellverbund eingeschränkt – nicht alle Teilnehmer bestätigt',
                    'time': clock((cluster.get('evidence') or {}).get('runtime_confirmed_at'))})
    return out


def build(snapshot, extras=None):
    """Page snapshot from the collector snapshot (with private device fields) and server extras."""
    extras = extras or {}
    control = extras.get('control')
    catalog = extras.get('catalog') or []
    solo_ids = set(extras.get('solo') or [])
    cluster = snapshot.get('cluster') or {}
    devices = [d for d in snapshot.get('devices') or [] if isinstance(d, dict) and isinstance(d.get('id'), str)]
    assignments = {a['device_id']: a for a in cluster.get('assignments') or [] if isinstance(a, dict) and a.get('device_id')}
    enrolled = [d for d in devices if d.get('state') != 'pending']
    free_slots = len(devices) - len(enrolled)
    memory = snapshot.get('model_memory') or {}
    pool = extras.get('pool') if isinstance(extras.get('pool'), dict) else None
    copy_states = {m['id']: m.get('state') for m in (pool or {}).get('members') or [] if isinstance(m, dict) and isinstance(m.get('id'), str)}
    out = {
        'generatedAt': snapshot.get('generated_at'),
        'nodes': [node(d, assignments.get(d['id']), solo_ids, (extras.get('history') or {}).get(d['id']), copy_states.get(d['id']), (extras.get('labels') or {}).get(d['id']),
                       ble_entry(extras.get('ble'), d['id'])) for d in enrolled],
        'discovery': extras.get('discovery') or {
            'pending': None,
            'note': (str(free_slots) + ' freie Plätze · ' if free_slots else '') + 'neues Handy per USB anstecken, dann wird es geprüft und aufgenommen',
            'canRescan': False},
        'models': models(cluster, control, devices) + pool_models(pool, catalog, extras.get('lb')),
        'containers': extras.get('containers') or [],
        'catalog': extras.get('apps') or [],
        'programs': programs(devices) + list(extras.get('programs') or []),
        'volumes': volumes(devices, catalog, solo_ids),
        'mesh': dict({'flights': [], 'recent': [], 'latency': {}}, **(extras.get('mesh') or {})),
        'herdr': extras.get('herdr') or {'connected': False, 'latencyMs': 0, 'feed': []},
        'llm': {'library': library(catalog, cluster, control, extras.get('fit'), extras.get('copies'), pool), 'requests': list(extras.get('requests') or [])},
        'rules': list(extras.get('rules') or []),
        'schedule': list(extras.get('schedule') or []),
        'heal': extras.get('heal'),
        'tasks': list(extras.get('tasks') or []),
        'alerts': alerts(snapshot, control) + app_alerts(snapshot, extras.get('labels'))
                  + signal_alerts(snapshot, extras.get('labels'), extras.get('ble'), set(assignments) | set(copy_states))
                  + front_alerts(snapshot, extras.get('labels'), extras.get('front')) + list(extras.get('alerts') or []),
        # Not part of the design contract: real figures the page adapter shows in
        # place of values the design would otherwise derive on its own.
        'live': {
            'modelMemory': {k: memory.get(k) for k in ('total_bytes', 'available_bytes', 'usable_bytes', 'used_bytes', 'planner_policy_budget_bytes', 'partial')},
            'clusterState': cluster.get('state'),
            'evidence': (cluster.get('evidence') or {}).get('detail'),
            'runtimeStale': (cluster.get('evidence') or {}).get('runtime_stale'),
            'collector': (snapshot.get('collector') or {}).get('state'),
            'unavailable': sorted(extras.get('unavailable') or []),
            'copies': {'state': pool.get('state'), 'model': pool.get('model_id'), 'error': pool.get('error'),
                       'members': [{'id': m.get('id'), 'state': m.get('state'), 'error': m.get('error')} for m in pool.get('members') or [] if isinstance(m, dict)]} if pool else None,
        },
    }
    if isinstance(extras.get('lb'), dict):
        out['lb'] = extras['lb']
    if extras.get('total'):
        out['total'] = list(extras['total'])
    return out
