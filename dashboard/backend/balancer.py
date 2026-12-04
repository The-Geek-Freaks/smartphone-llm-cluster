"""Request distribution over whole-model copies on several phones.

Pure bookkeeping: no network and no phone access happen here. The server asks
`acquire` which copy takes the next request and reports back with `release`.

Strategies (names follow the page): `least` sends a request where it is expected
to finish soonest, `rr` goes round the copies in turn, `eco` prefers phones with a
full battery and a cool case.
"""
import collections
import threading
import time

STRATEGIES = ('least', 'rr', 'eco')
DEFAULT_RATE = 1.0   # tokens per second assumed for a copy nobody has measured yet
RATE_BLEND = 0.3     # weight of a new measurement against the running value


class Busy(Exception):
    """No copy can take the request: `no_backend` or `queue_timeout`."""


def eco_weight(battery, temp, throttled=False, charging=None):
    """Share weight of the page's "Akku schonen": full, cool phones first."""
    level = 1.0 if charging is True or not isinstance(battery, (int, float)) else max(0.0, min(1.0, battery / 100))
    heat = max(0.1, (52 - temp) / 22) if isinstance(temp, (int, float)) else 1.0
    return max(0.05, level * min(1.0, heat)) * (0.3 if throttled else 1.0)


class Balancer:
    def __init__(self, clock=time.monotonic, window=60.0, history=2000):
        self.clock = clock
        self.window = window
        self.cond = threading.Condition()
        self.backends = {}
        self.order = []
        self.strategy = 'least'
        self.waiting = 0
        self.turn = 0
        self.log = collections.deque(maxlen=history)

    # ------------------------------------------------------------ configuration
    def configure(self, backends):
        """Replace the set of copies. Counters of copies that stay are kept."""
        with self.cond:
            fresh = {}
            for item in backends:
                name = item['id']
                slots = item.get('slots')
                rate = item.get('rate')
                old = self.backends.get(name)
                entry = old or {'id': name, 'inflight': 0, 'served': 0, 'failed': 0, 'tokens': 0, 'healthy': True,
                                'battery': None, 'temp': None, 'throttled': False, 'charging': None, 'rate': None, 'measured': False}
                entry['slots'] = slots if type(slots) is int and slots >= 1 else 1
                if not entry['measured'] and isinstance(rate, (int, float)) and rate > 0:
                    entry['rate'] = float(rate)
                    entry['measured'] = bool(item.get('measured'))
                fresh[name] = entry
            self.backends = fresh
            self.order = sorted(fresh)
            self.cond.notify_all()

    def set_strategy(self, name):
        if name not in STRATEGIES:
            raise ValueError('unknown_strategy')
        with self.cond:
            self.strategy = name
            self.cond.notify_all()

    def mark(self, name, **fields):
        """Update what is known about one copy: healthy, battery, temp, throttled, charging."""
        with self.cond:
            entry = self.backends.get(name)
            if entry is None:
                return False
            for key in ('healthy', 'battery', 'temp', 'throttled', 'charging'):
                if key in fields:
                    entry[key] = fields[key]
            self.cond.notify_all()
            return True

    # ---------------------------------------------------------------- selection
    def _free(self, skip):
        return [b for b in (self.backends[n] for n in self.order) if b['healthy'] and b['id'] not in skip and b['inflight'] < b['slots']]

    def _pick(self, skip):
        free = self._free(skip)
        if not free:
            return None
        if self.strategy == 'rr':
            names = self.order
            for step in range(1, len(names) + 1):
                candidate = self.backends[names[(self.turn + step) % len(names)]]
                if candidate in free:
                    self.turn = (self.turn + step) % len(names)
                    return candidate
        if self.strategy == 'eco':
            return max(free, key=lambda b: (eco_weight(b['battery'], b['temp'], b['throttled'], b['charging']) / (b['inflight'] + 1), b['id']))
        # least: the copy on which this request is expected to finish soonest. Requests
        # that share a phone share its speed, so a busy fast phone competes with an
        # idle slower one on equal terms.
        return min(free, key=lambda b: ((b['inflight'] + 1) / (b['rate'] or DEFAULT_RATE), b['id']))

    def acquire(self, timeout=30.0, skip=()):
        """Name of the copy that takes the next request; waits while every slot is taken."""
        skip = set(skip)
        deadline = self.clock() + timeout
        with self.cond:
            while True:
                chosen = self._pick(skip)
                if chosen is not None:
                    chosen['inflight'] += 1
                    chosen['alone'] = chosen['inflight'] == 1
                    return chosen['id']
                if not any(b['healthy'] and b['id'] not in skip for b in self.backends.values()):
                    raise Busy('no_backend')
                remaining = deadline - self.clock()
                if remaining <= 0:
                    raise Busy('queue_timeout')
                self.waiting += 1
                try:
                    self.cond.wait(min(remaining, 1.0))
                finally:
                    self.waiting -= 1

    def release(self, name, seconds=None, tokens=None, rate=None, ok=True):
        """Report the end of a request: how long it took and how many tokens it produced.

        The speed learned for a copy is tokens per second of the whole request, so the
        time before the first token counts too: a phone that decodes fast but takes
        seconds to read the prompt is slow for whoever waits. `rate` (the phone's own
        decode rate) is used only when the request did not report its tokens.
        """
        with self.cond:
            entry = self.backends.get(name)
            if entry is None:
                return
            alone = entry.get('alone') and entry['inflight'] == 1
            entry['inflight'] = max(0, entry['inflight'] - 1)
            if entry['inflight'] == 0:
                entry['alone'] = False
            if ok:
                entry['served'] += 1
                if type(tokens) is int and tokens > 0:
                    entry['tokens'] += tokens
                    if isinstance(seconds, (int, float)) and seconds > 0:
                        rate = tokens / seconds
                # Only a request that had the phone to itself says how fast the phone is.
                if alone and isinstance(rate, (int, float)) and rate > 0:
                    entry['rate'] = float(rate) if not entry['measured'] or not entry['rate'] else entry['rate'] * (1 - RATE_BLEND) + rate * RATE_BLEND
                    entry['measured'] = True
            else:
                entry['failed'] += 1
            self.log.append((self.clock(), name, seconds if isinstance(seconds, (int, float)) else None, tokens if type(tokens) is int else 0, bool(ok)))
            self.cond.notify_all()

    # ----------------------------------------------------------------- reporting
    def rates(self):
        with self.cond:
            return {b['id']: b['rate'] for b in self.backends.values() if b['measured'] and b['rate']}

    def snapshot(self):
        now = self.clock()
        with self.cond:
            recent = [e for e in self.log if now - e[0] <= self.window]
            done = [e for e in recent if e[4]]
            times = sorted(e[2] for e in done if e[2] is not None)
            shares = {}
            for e in done:
                shares[e[1]] = shares.get(e[1], 0) + 1
            return {
                'strategy': self.strategy,
                'rps': round(len(done) / self.window, 3),
                'latencyMs': round(sum(times) / len(times) * 1000) if times else 0,
                'p95Ms': round(times[min(len(times) - 1, int(len(times) * 0.95))] * 1000) if times else 0,
                'queue': self.waiting,
                'tokensPerSecond': round(sum(e[3] for e in done) / self.window, 2),
                'failed': len(recent) - len(done),
                'shares': shares,
                'copies': [{'id': b['id'], 'healthy': b['healthy'], 'slots': b['slots'], 'inflight': b['inflight'], 'served': b['served'], 'failed': b['failed'],
                            'tokPerSec': round(b['rate'], 2) if b['rate'] else None, 'measured': b['measured']} for b in (self.backends[n] for n in self.order)],
            }
