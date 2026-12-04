import threading
import time
import unittest

import balancer


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def make(backends, strategy='least', clock=None):
    b = balancer.Balancer(clock=clock or time.monotonic)
    b.configure(backends)
    b.set_strategy(strategy)
    return b


class LeastTests(unittest.TestCase):
    def test_idle_request_goes_to_the_fastest_copy(self):
        b = make([{'id': 'slow', 'slots': 4, 'rate': 2.0}, {'id': 'fast', 'slots': 4, 'rate': 6.0}])
        self.assertEqual(b.acquire(), 'fast')

    def test_second_request_weighs_a_busy_fast_phone_against_an_idle_slow_one(self):
        b = make([{'id': 'slow', 'slots': 4, 'rate': 2.0}, {'id': 'fast', 'slots': 4, 'rate': 6.0}])
        self.assertEqual(b.acquire(), 'fast')
        # fast would now give 6/2 = 3 per request, still more than the idle slow phone's 2
        self.assertEqual(b.acquire(), 'fast')
        # a third on fast would get 2, the same as slow alone: the tie goes by name
        self.assertEqual(b.acquire(), 'fast')
        self.assertEqual(b.acquire(), 'slow')

    def test_full_copy_is_skipped(self):
        b = make([{'id': 'a', 'slots': 1, 'rate': 9.0}, {'id': 'b', 'slots': 1, 'rate': 1.0}])
        self.assertEqual([b.acquire(), b.acquire()], ['a', 'b'])

    def test_unmeasured_copy_uses_the_default_rate(self):
        b = make([{'id': 'a', 'slots': 1}, {'id': 'b', 'slots': 1, 'rate': 0.5}])
        self.assertEqual(b.acquire(), 'a')


class RoundRobinTests(unittest.TestCase):
    def test_turns_are_even(self):
        b = make([{'id': x, 'slots': 4, 'rate': r} for x, r in (('a', 9.0), ('b', 1.0), ('c', 3.0))], 'rr')
        picks = []
        for _ in range(6):
            name = b.acquire()
            picks.append(name)
            b.release(name)
        self.assertEqual(sorted(picks), ['a', 'a', 'b', 'b', 'c', 'c'])
        self.assertEqual(len(set(picks[:3])), 3)

    def test_unhealthy_copy_is_left_out(self):
        b = make([{'id': 'a', 'slots': 1}, {'id': 'b', 'slots': 1}], 'rr')
        b.mark('a', healthy=False)
        for _ in range(3):
            name = b.acquire()
            self.assertEqual(name, 'b')
            b.release(name)


class EcoTests(unittest.TestCase):
    def test_full_cool_phone_first(self):
        b = make([{'id': 'hot', 'slots': 2}, {'id': 'cool', 'slots': 2}, {'id': 'empty', 'slots': 2}], 'eco')
        b.mark('hot', battery=100, temp=50)
        b.mark('cool', battery=95, temp=30)
        b.mark('empty', battery=15, temp=30, charging=False)
        self.assertEqual(b.acquire(), 'cool')

    def test_charging_phone_counts_as_full(self):
        self.assertGreater(balancer.eco_weight(20, 30, charging=True), balancer.eco_weight(60, 30, charging=False))

    def test_throttled_phone_gets_less(self):
        self.assertLess(balancer.eco_weight(100, 30, throttled=True), balancer.eco_weight(100, 30))


class QueueTests(unittest.TestCase):
    def test_no_healthy_copy_fails_at_once(self):
        b = make([{'id': 'a', 'slots': 1}])
        b.mark('a', healthy=False)
        with self.assertRaises(balancer.Busy) as caught:
            b.acquire(timeout=5)
        self.assertEqual(str(caught.exception), 'no_backend')

    def test_skipping_every_copy_fails_at_once(self):
        b = make([{'id': 'a', 'slots': 1}])
        with self.assertRaises(balancer.Busy):
            b.acquire(timeout=5, skip={'a'})

    def test_waits_for_a_slot_and_counts_the_queue(self):
        b = make([{'id': 'a', 'slots': 1}])
        first = b.acquire()
        got = []
        worker = threading.Thread(target=lambda: got.append(b.acquire(timeout=5)))
        worker.start()
        deadline = time.monotonic() + 2
        while b.snapshot()['queue'] != 1 and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(b.snapshot()['queue'], 1)
        b.release(first)
        worker.join(2)
        self.assertEqual(got, ['a'])
        self.assertEqual(b.snapshot()['queue'], 0)

    def test_queue_timeout(self):
        b = make([{'id': 'a', 'slots': 1}])
        b.acquire()
        with self.assertRaises(balancer.Busy) as caught:
            b.acquire(timeout=0.05)
        self.assertEqual(str(caught.exception), 'queue_timeout')


class MeasurementTests(unittest.TestCase):
    def test_rate_is_learned_only_from_a_request_that_ran_alone(self):
        b = make([{'id': 'a', 'slots': 4, 'rate': 5.0}])
        one = b.acquire()
        two = b.acquire()
        b.release(one, seconds=2, tokens=10, rate=2.0)
        b.release(two, seconds=2, tokens=10, rate=2.0)
        self.assertEqual(b.rates(), {})
        solo = b.acquire()
        b.release(solo, seconds=2, tokens=10, rate=4.0)
        # the whole request counts: ten tokens in two seconds, not the phone's decode rate
        self.assertEqual(b.rates(), {'a': 5.0})

    def test_decode_rate_is_the_fallback_when_tokens_are_unknown(self):
        b = make([{'id': 'a', 'slots': 1}])
        name = b.acquire()
        b.release(name, seconds=2, tokens=None, rate=4.0)
        self.assertEqual(b.rates(), {'a': 4.0})

    def test_a_slow_start_makes_a_fast_decoder_a_slow_copy(self):
        b = make([{'id': 'quick_start', 'slots': 1}, {'id': 'slow_start', 'slots': 1}])
        for name, seconds in (('quick_start', 2.0), ('slow_start', 9.0)):
            b.mark('quick_start', healthy=name == 'quick_start')
            b.mark('slow_start', healthy=name == 'slow_start')
            self.assertEqual(b.acquire(), name)
            b.release(name, seconds=seconds, tokens=128, rate=70.0)
        b.mark('quick_start', healthy=True)
        b.mark('slow_start', healthy=True)
        self.assertEqual(b.acquire(), 'quick_start')

    def test_measured_rate_is_blended_and_survives_reconfiguration(self):
        b = make([{'id': 'a', 'slots': 1, 'rate': 5.0}])
        for rate in (4.0, 6.0):
            name = b.acquire()
            b.release(name, seconds=1, tokens=None, rate=rate)
        self.assertAlmostEqual(b.rates()['a'], 4.0 * 0.7 + 6.0 * 0.3)
        b.configure([{'id': 'a', 'slots': 2, 'rate': 1.0}, {'id': 'b', 'slots': 1, 'rate': 2.0}])
        self.assertAlmostEqual(b.rates()['a'], 4.6)
        self.assertEqual(b.snapshot()['copies'][0]['slots'], 2)

    def test_failed_request_is_counted_and_teaches_nothing(self):
        b = make([{'id': 'a', 'slots': 1}])
        name = b.acquire()
        b.release(name, seconds=1, tokens=0, rate=9.0, ok=False)
        snap = b.snapshot()
        self.assertEqual((snap['failed'], snap['copies'][0]['failed'], b.rates()), (1, 1, {}))

    def test_snapshot_counts_the_window(self):
        clock = Clock()
        b = make([{'id': 'a', 'slots': 2}, {'id': 'b', 'slots': 2}], 'rr', clock)
        for seconds, tokens in ((2.0, 20), (4.0, 40), (6.0, 60)):
            name = b.acquire()
            b.release(name, seconds=seconds, tokens=tokens, rate=10.0)
        snap = b.snapshot()
        self.assertEqual(snap['rps'], round(3 / 60, 3))
        self.assertEqual(snap['latencyMs'], 4000)
        self.assertEqual(snap['tokensPerSecond'], 2.0)
        self.assertEqual(sum(snap['shares'].values()), 3)
        clock.now += 61
        self.assertEqual(b.snapshot()['rps'], 0)

    def test_unknown_strategy_is_refused(self):
        b = make([{'id': 'a', 'slots': 1}])
        with self.assertRaises(ValueError):
            b.set_strategy('random')

    def test_release_of_a_removed_copy_is_ignored(self):
        b = make([{'id': 'a', 'slots': 1}])
        name = b.acquire()
        b.configure([])
        b.release(name, seconds=1, tokens=1, rate=1.0)
        self.assertEqual(b.snapshot()['copies'], [])


if __name__ == '__main__':
    unittest.main()
