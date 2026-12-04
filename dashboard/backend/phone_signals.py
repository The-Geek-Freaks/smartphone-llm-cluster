"""Two readings per phone that the page shows next to the collector's figures.

clock_cap: how far a phone has capped its CPU clock. Measured 04.12.2026 on the Pixel 9 Pro:
under steady load the three cores the model runs on went from 2.6 GHz to a cap of 1.8 GHz
within a minute and the model from 4.5 to 2.4 tokens per second, long before the thermal
status reached a level the collector treated as a hold.

ble_view: what the Bluetooth heartbeat of the agent app reports, a way to tell that a phone
is alive which does not depend on the WLAN.

Pure parsing and arithmetic; reading the phones is the caller's business.
"""

CAPPED_BELOW_PERCENT = 90   # a lowest cap under this share of the hardware maximum counts as throttled
FRESH_SECONDS = 45          # a sighting older than this no longer shows that the phone is alive
COUNTER_SECONDS = 90        # the sender's counter must have moved within this time (ticks every 10 s)


def clock_cap(text):
    """Lowest clock cap of a phone as a share of that core's hardware maximum.

    text is the output of reading every core's scaling_max_freq followed by every core's
    cpuinfo_max_freq (one number per line, same core order in both halves). Returns
    {'percent', 'capped_cores', 'cores'} or None when the text is not such a listing.
    """
    if not isinstance(text, str):
        return None
    lines = text.split()
    if not lines or len(lines) % 2 or len(lines) > 512 or any(not x.isdigit() for x in lines):
        return None
    half = len(lines) // 2
    caps, tops = [int(x) for x in lines[:half]], [int(x) for x in lines[half:]]
    if any(top <= 0 or cap <= 0 or cap > top for cap, top in zip(caps, tops)):
        return None
    shares = [cap * 100 / top for cap, top in zip(caps, tops)]
    return {'percent': round(min(shares)), 'capped_cores': sum(1 for s in shares if s < 99.5), 'cores': half}


def is_capped(cap):
    return isinstance(cap, dict) and isinstance(cap.get('percent'), (int, float)) and cap['percent'] < CAPPED_BELOW_PERCENT


def slot_id(name):
    """The 16-bit identifier the agent app sends for a slot name (FNV-1a, upper xor lower half), as four hex digits."""
    value = 0x811C9DC5
    for byte in str(name).encode('ascii', 'replace'):
        value = ((value ^ byte) * 0x01000193) & 0xFFFFFFFF
    return '%04x' % (((value >> 16) ^ value) & 0xFFFF)


def _seconds(value):
    return value / 1000 if isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0 else None


def ble_view(states, sightings, names):
    """Fleet view of the Bluetooth heartbeat.

    states: {device_id: content of ble-state.json or None}; sightings: {listener_id: content of
    ble-sightings.json}; names: every enrolled device id. Returns
    {'senders': [ids], 'listeners': [ids], 'heard': {id: {'by', 'age_s', 'rssi', 'fresh'}}, 'problems': {id: text}}.
    A phone counts as heard through the listener with the most recent sighting of it.
    """
    states = states if isinstance(states, dict) else {}
    names = [n for n in names if isinstance(n, str)]
    ids = {}
    for name in names:
        state = states.get(name)
        own = state.get('slot_id') if isinstance(state, dict) else None
        ids[own if isinstance(own, str) and own else slot_id(name)] = name
    senders, listeners, problems = [], [], {}
    for name in names:
        state = states.get(name)
        if not isinstance(state, dict):
            continue
        if state.get('sending') is True:
            senders.append(name)
        elif state.get('send_requested') is True and isinstance(state.get('send_error'), str) and state['send_error']:
            problems[name] = state['send_error']
        if state.get('listening') is True and state.get('service_running') is True:
            listeners.append(name)
    heard = {}
    for listener in listeners:
        table = (sightings or {}).get(listener)
        for item in table.get('sightings') if isinstance(table, dict) and isinstance(table.get('sightings'), list) else []:
            if not isinstance(item, dict):
                continue
            name = ids.get(str(item.get('id')).lower())
            age, moved = _seconds(item.get('age_ms')), _seconds(item.get('counter_age_ms'))
            if name is None or name == listener or age is None:
                continue
            entry = {'by': listener, 'age_s': round(age), 'rssi': item.get('rssi_dbm') if isinstance(item.get('rssi_dbm'), int) else None,
                     'fresh': age <= FRESH_SECONDS and moved is not None and moved <= COUNTER_SECONDS}
            best = heard.get(name)
            if best is None or (entry['fresh'], -entry['age_s']) > (best['fresh'], -best['age_s']):
                heard[name] = entry
    return {'senders': senders, 'listeners': listeners, 'heard': heard, 'problems': problems}
