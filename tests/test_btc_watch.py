from datetime import date, datetime, timedelta, timezone
from unittest import TestCase

from forexlab.btc_watch import watch
from forexlab.demo import demo_bars
from forexlab.feeds import Snapshot
from forexlab.mt5_readonly import ReadOnlyMarketDataError
from forexlab.signal import Bar

UTC = timezone.utc


class BtcWatchTests(TestCase):
    def test_waits_for_current_signal_and_alerts_once_without_any_execution_port(self):
        bars = demo_bars(symbol='BTCUSD')[:38]
        close = bars[-2].time + timedelta(minutes=5)
        rows = iter((Snapshot(close - timedelta(minutes=5), tuple(bars[:-2]), 'BTCUSD'),
                     Snapshot(close, tuple(bars[:-1]), 'BTCUSD')))
        emitted, sleeps = [], []
        result = watch(lambda: next(rows), close.date(), weekday=False, clock=lambda: close,
                       pause=sleeps.append, emit=emitted.append)
        self.assertEqual(result.side, 'long')
        self.assertEqual(len(sleeps), 1)
        self.assertEqual(sum(line.startswith('BTCUSD SETUP FOUND') for line in emitted), 1)

    def test_weekday_requires_explicit_opt_in_and_shuts_at_cutoff(self):
        friday = date(2026, 12, 25)
        for hour, weekday in ((12, False), (23, True)):
            with self.subTest(hour=hour, weekday=weekday):
                now = datetime(2026, 12, 25, hour, tzinfo=UTC)
                calls = []
                self.assertIsNone(watch(lambda: calls.append(True), friday, weekday=weekday,
                                        clock=lambda: now, emit=lambda _: None))
                self.assertEqual(calls, [])

    def test_stale_feed_never_alerts_and_recovers_on_the_next_poll(self):
        friday = date(2026, 12, 25)
        now = datetime(2026, 12, 25, 12, tzinfo=UTC)
        moments = iter((now, now + timedelta(seconds=10), now + timedelta(hours=11)))
        emitted = []
        def data():
            raise ReadOnlyMarketDataError('stale', now)
        self.assertIsNone(watch(data, friday, weekday=True, clock=lambda: next(moments),
                                pause=lambda _: None, emit=emitted.append))
        self.assertEqual(sum('stale' in line for line in emitted), 1)
        self.assertFalse(any('SETUP FOUND' in line for line in emitted))

    def test_expired_signal_does_not_alert(self):
        bars = demo_bars(symbol='BTCUSD')[:38]
        as_of = bars[-1].time + timedelta(minutes=5)
        emitted = []
        self.assertIsNone(watch(lambda: Snapshot(as_of, tuple(bars), 'BTCUSD'), as_of.date(), weekday=False,
                                clock=lambda: as_of, emit=emitted.append, once=True))
        self.assertFalse(any('SETUP FOUND' in line for line in emitted))
