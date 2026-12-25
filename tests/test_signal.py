import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal as D

ANCHOR = datetime(2025, 1, 6, 7, tzinfo=timezone.utc)


def bar(offset, o, h, l, c):
    from forexlab.signal import Bar

    return Bar(ANCHOR + timedelta(minutes=5 * offset), *map(D, (o, h, l, c)))


def history():
    prior = [bar(i, '2304.00', '2305.50', '2303.50', '2304.75') for i in range(-36, 0)]
    prior[-13] = bar(-13, '2301.10', '2301.25', '2300.25', '2300.50')
    prior[-12] = bar(-12, '2301.90', '2308.00', '2301.75', '2306.50')
    return prior


def sweep(offset=0):
    return bar(offset, '2303.25', '2304.25', '2300.75', '2302.25')


def mirror(b):
    from forexlab.signal import Bar

    p = D('4608')
    return Bar(b.time, p - b.open, p - b.low, p - b.high, p - b.close)


def setup(prior=None):
    from forexlab.signal import make_setup

    return make_setup(ANCHOR, {b.time: b for b in (history() if prior is None else prior)})


class SignalTests(unittest.TestCase):
    def test_gap_through_zone_consumes_without_signal(self):
        armed, _ = setup()
        gap = bar(0, '2299.80', '2300.20', '2299.70', '2299.95')
        self.assertIsNone(armed.inspect(gap, flat=True))
        self.assertEqual(armed.touches, [('long', 'gap_past_zone')])
        self.assertIsNone(armed.inspect(sweep(1), flat=True))

    def test_box_swept_on_both_sides_disarms_before_consuming_a_zone(self):
        armed, _ = setup()
        both = bar(0, '2304', '2308.50', '2300.75', '2302.25')
        self.assertIsNone(armed.inspect(both, flat=True))
        self.assertEqual(armed.state, 'both_edges_swept')
        self.assertIsNone(armed.inspect(sweep(1), flat=True))

    def test_most_recent_fresh_eligible_zone_is_frozen(self):
        prior = history()
        prior[-5] = bar(-5, '2302.35', '2302.50', '2302.10', '2302.25')
        prior[-4] = bar(-4, '2302.60', '2307.00', '2302.55', '2306.00')
        armed, _ = setup(prior)
        self.assertEqual(armed.zones['long'].block_open, prior[-5].time)

    def test_only_first_eleven_closes_are_eligible(self):
        armed, _ = setup()
        self.assertIsNone(armed.inspect(sweep(11), flat=True))
        self.assertEqual(armed.inspect(sweep(10), flat=True).time, ANCHOR + timedelta(minutes=55))

    def test_gold_long_uses_strict_frozen_wick_and_sweep_reclaim(self):
        armed, reason = setup()
        self.assertEqual(reason, 'armed')
        signal = armed.inspect(sweep(), flat=True)
        self.assertEqual((signal.side, signal.stop, signal.target), ('long', D('2300.25'), D('2308')))
        self.assertEqual((signal.low, signal.zone.low, signal.zone.high),
                         (D('2301.75'), D('2300.25'), D('2301.25')))
        self.assertEqual(signal.time, ANCHOR + timedelta(minutes=5))
        self.assertEqual(armed.state, 'signal')
