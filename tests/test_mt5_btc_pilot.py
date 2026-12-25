"""Synthetic XM stand-in; this module never imports or connects to MT5."""
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal as D
from types import SimpleNamespace
import unittest

from forexlab.mt5_preflight import DemoIdentity, PreflightError, PreflightPolicy
from tests.test_demo_entry import PilotStandIn
from tests.test_mt5_preflight import DATA_DIR, INSTALL

SERVER = 'XMGlobal-MT5 9'
SYMBOL = 'BTCUSD#'
POLICY = PreflightPolicy(D('12'), 25, 25, D('10'), D('0.25'))


class XMStandIn(PilotStandIn):
    ORDER_FILLING_IOC = 1

    def __init__(self, *, direction=0, days=-1, offset=120):
        super().__init__()
        self.use_scenario('BTCUSD', direction)
        self.info.name = SYMBOL
        self.info.filling_mode = 2
        self.info.order_mode = 127
        self.info.trade_tick_size = self.info.volume_min = self.info.volume_step = 0.01
        self.info.currency_profit = 'USD'
        self.account.server = SERVER
        self.shift(timedelta(days=days, hours=-1 if days == -1 and direction == 0 else 0),
                   timedelta(minutes=offset))
        self.now += timedelta(seconds=20)
        self.tick.time_msc += 20000
        self.tick.time += 20

    def shift(self, utc_change, broker_offset):
        self.now += utc_change
        self.signal_close += utc_change
        seconds = int((utc_change + broker_offset).total_seconds())
        self.tick.time_msc += seconds * 1000
        self.tick.time = self.tick.time_msc // 1000
        self.rows = [dict(row, time=row['time'] + seconds) for row in self.rows]

    def initialize(self, *args, **kwargs):
        self.calls.append(('initialize', args, kwargs))
        return True

    def shutdown(self):
        self.calls.append(('shutdown',))

    def order_send(self, request):
        self.calls.append(('send', request.copy()))
        if self.reply is None:
            raise TimeoutError('invented timeout')
        result = self.simulate_entry(request)
        self.history_orders[0].type_filling = 1
        if self.reply['retcode'] == 10010:
            self.history_orders[0].state = 2
            self.history_orders[0].volume_current = 0.006
            self.history_deals[0].volume = self.positions[0].volume = 0.004
        return result


class XMPreflightTests(unittest.TestCase):
    def setUp(self):
        self.api = XMStandIn()
        self.expected = DemoIdentity(INSTALL, DATA_DIR, 42, SERVER)

    def check(self, *, day=None, weekday=True, offset=120, alias=SYMBOL, fill='IOC', policy=POLICY):
        from forexlab.mt5_btc_pilot import BtcScope, preflight_btc_pilot
        scope = BtcScope(self.api.now.date() if day is None else day, weekday, offset, alias, fill)
        return preflight_btc_pilot(self.api, expected=self.expected, scope=scope, policy=policy,
                                   clock=lambda: self.api.now)

    def test_pinned_friday_uses_strategy_btc_and_checks_only_market_ioc_for_xm_alias(self):
        checked = self.check()
        request = dict(checked.request)
        self.assertEqual(self.api.now.weekday(), 4)
        self.assertEqual(checked.signal.time, self.api.signal_close)
        self.assertEqual({k: request[k] for k in ('action', 'symbol', 'type', 'volume', 'type_filling')},
                         dict(action=1, symbol=SYMBOL, type=0, volume=0.01, type_filling=1))
        self.assertTrue(0 < request['sl'] < self.api.tick.bid < self.api.tick.ask < request['tp'])
        self.assertNotIn('price', request)
        self.assertNotIn('deviation', request)
        self.assertIn(('bars', SYMBOL, 5, 1, 48), self.api.calls)
        self.assertTrue(all(call[1] == SYMBOL for call in self.api.calls if call[0] in ('bars', 'symbol', 'tick')))
        self.assertIn(('check', request), self.api.calls)
        self.assertFalse(any(call[0] == 'send' for call in self.api.calls))

    def test_scope_must_match_exact_date_alias_server_and_weekday_opt_in(self):
        for options, reason in ((dict(weekday=False), 'weekday'), (dict(day=date(2030, 1, 1)), 'UTC date'),
                                (dict(alias='BTCUSD'), 'BTCUSD#'), (dict(alias='GOLD.i#'), 'BTCUSD#'),
                                (dict(fill='FOK'), 'IOC'), (dict(offset=0), 'offset')):
            with self.subTest(options=options), self.assertRaisesRegex(PreflightError, reason):
                self.check(**options)
        self.expected = replace(self.expected, server='Other Demo')
        with self.assertRaisesRegex(PreflightError, 'XMGlobal-MT5 9'):
            self.check()
        self.assertEqual(self.api.calls, [])

    def test_weekend_defaults_and_summer_clock_hold_for_the_other_side(self):
        self.api = XMStandIn(direction=1, days=0, offset=180)
        result = self.check(weekday=False, offset=180)
        self.assertEqual(result.signal.side, 'short')
        self.assertEqual(result.signal.time, self.api.signal_close)
        with self.assertRaisesRegex(PreflightError, 'weekday'):
            self.check(weekday=True, offset=180)
        self.api.shift(timedelta(hours=23 - self.api.now.hour), timedelta(0))
        with self.assertRaisesRegex(PreflightError, 'schedule'):
            self.check(weekday=False, offset=180)

    def test_rejects_bad_broker_clock_and_raw_or_stale_bars_before_check(self):
        for change, reason in ((timedelta(seconds=12), 'clock|tick'), (timedelta(seconds=-12), 'clock|tick')):
            with self.subTest(change=change), self.assertRaisesRegex(PreflightError, reason):
                self.api = XMStandIn()
                self.api.now += change
                self.check()
        self.api = XMStandIn()
        with self.assertRaisesRegex(PreflightError, 'clock|tick'):
            self.check(offset=180)
        self.api.tick.time += 1
        with self.assertRaisesRegex(PreflightError, 'clock|tick'):
            self.check()
        self.api = XMStandIn()
        self.api.rows = [dict(row, time=row['time'] - 7200) for row in self.api.rows]
        with self.assertRaisesRegex(PreflightError, 'stale'):
            self.check()
        self.assertNotIn('check', [call[0] for call in self.api.calls])

    def test_broker_mode_fill_mask_and_exact_minimum_contract_are_pinned(self):
        for field, value in (('filling_mode', 0), ('filling_mode', 1), ('filling_mode', 3), ('filling_mode', 6),
                             ('trade_exemode', 1), ('trade_mode', 3), ('order_mode', 49),
                             ('volume_step', 0.001), ('volume_min', 0.02), ('trade_tick_size', 0.02),
                             ('name', 'BTCUSD'), ('currency_profit', 'EUR')):
            with self.subTest(field=field, value=value):
                self.api = XMStandIn()
                setattr(self.api.info, field, value)
                with self.assertRaises(PreflightError):
                    self.check()
                self.assertNotIn('check', [call[0] for call in self.api.calls])
        self.api = XMStandIn()
        self.api.ORDER_FILLING_IOC = 2
        with self.assertRaisesRegex(PreflightError, 'ORDER_FILLING_IOC'):
            self.check()

    def test_clean_day_queries_union_of_utc_and_broker_windows_without_filtering(self):
        self.check()
        midnight = self.api.now.replace(hour=0, minute=0, second=0, microsecond=0)
        start, end = (int(midnight.timestamp()), int(self.api.now.timestamp()))
        checked_calls = self.api.calls[:]
        for method in ('history_deals', 'history_orders'):
            _, (lo, hi), kwargs = next(call for call in checked_calls if call[0] == method)
            self.assertLess(lo, start)
            self.assertGreater(hi, end + 180 * 60)
            self.assertEqual(kwargs, {})
            for unknown in (None, (SimpleNamespace(time=start - 60),)):
                self.api = XMStandIn()
                setattr(self.api, method, lambda *args: unknown)
                with self.assertRaisesRegex(PreflightError, 'history'):
                    self.check()

    def test_minimum_lot_risk_is_not_overridden_by_ioc(self):
        self.api.account.balance = self.api.account.equity = 1
        with self.assertRaisesRegex(PreflightError, 'minimum lot exceeds'):
            self.check()
        self.assertNotIn('check', [call[0] for call in self.api.calls])
