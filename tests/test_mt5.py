from datetime import timedelta
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from tests.test_signal import ANCHOR, bar, history, sweep
from tests.test_btcusd import SATURDAY, SUNDAY, btc_scenario


class FeedDouble:
    ACCOUNT_TRADE_MODE_DEMO = 0
    TIMEFRAME_M5 = 5

    def __init__(self, root):
        self.calls = []
        self.account = SimpleNamespace(login=654321, server='Private-Example', trade_mode=0)
        self.terminal = SimpleNamespace(path=str(root), connected=True, tradeapi_disabled=True)
        self.symbol = SimpleNamespace(name='XAUUSD')
        bars = [bar(i, '2304', '2305.5', '2303.5', '2304.75') for i in range(-47, -36)]
        self.rows = [dict(time=int(b.time.timestamp()), open=float(b.open), high=float(b.high),
                          low=float(b.low), close=float(b.close)) for b in bars + history() + [sweep()]]

    def initialize(self, path, **kwargs):
        self.calls.append(('initialize', path, kwargs))
        return True

    def account_info(self):
        return self.account

    def terminal_info(self):
        return self.terminal

    def symbol_info(self, name):
        self.calls.append(('symbol', name))
        return self.symbol

    def copy_rates_from_pos(self, *args):
        self.calls.append(args)
        return self.rows

    def shutdown(self):
        self.calls.append(('shutdown',))


class MT5Tests(unittest.TestCase):
    def setUp(self):
        from forexlab.mt5_readonly import MT5ReadOnly

        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.exe = root / 'terminal64.exe'
        self.exe.touch()
        self.api = FeedDouble(root)
        self.feed = MT5ReadOnly(self.api, self.exe, 654321, 'Private-Example',
                                clock=lambda: ANCHOR + timedelta(minutes=6))

    def test_reads_position_one_and_reports_only_sanitized_market_candidate(self):
        from forexlab.mt5_readonly import analyze_snapshot
        from forexlab.report import json_text

        report = analyze_snapshot(self.feed.snapshot('XAUUSD'))
        encoded = json_text(report)
        for secret in ('654321', 'Private-Example', 'terminal64.exe'):
            self.assertNotIn(secret, encoded)
        facts = json.loads(encoded)
        self.assertEqual(facts['execution']['state'], 'broker_exposure_not_inspected')
        self.assertFalse(facts['execution']['real_orders_enabled'])
        self.assertEqual(facts['decision']['state'], 'market_candidate')
        self.assertEqual(facts['signals'][0]['side'], 'long')
        self.assertEqual(facts['trades'], [])
        self.assertIn(('XAUUSD', 5, 1, 48), self.api.calls)
        start = self.api.calls[0]
        self.assertEqual(start, ('initialize', str(self.exe.resolve()), {'timeout': 5000}))
        self.assertEqual(self.api.calls[-1], ('shutdown',))

    def test_wrong_symbol_never_initializes_terminal(self):
        for symbol in ('EURUSD', 'XAUUSDm', 'xauusd'):
            with self.subTest(symbol=symbol), self.assertRaisesRegex(ValueError, 'exact symbol XAUUSD'):
                self.feed.snapshot(symbol)
        self.assertEqual(self.api.calls, [])

    def test_blocks_wrong_account_mode_and_disabled_external_trading_requirement(self):
        for obj, field, value, reason in (
                (self.api.account, 'trade_mode', 2, 'not demo'),
                (self.api.account, 'trade_mode', 1, 'not demo'),
                (self.api.account, 'server', 'Different', 'identity'),
                (self.api.account, 'login', 1, 'identity'),
                (self.api.terminal, 'path', 'different', 'terminal identity'),
                (self.api.terminal, 'tradeapi_disabled', False, 'disabled'),
                (self.api.symbol, 'name', 'XAUUSD.a', 'exact symbol')):
            with self.subTest(field=field, value=value):
                old = getattr(obj, field)
                setattr(obj, field, value)
                with self.assertRaisesRegex(ValueError, reason):
                    self.feed.snapshot('XAUUSD')
                self.assertEqual(self.api.calls[-1], ('shutdown',))
                self.assertNotIn(('XAUUSD', 5, 1, 48), self.api.calls)
                setattr(obj, field, old)

    def test_rejects_stale_gapped_invalid_or_duplicate_market_data(self):
        original = self.api.rows
        invalid_price = dict(original[-1], low=float('nan'))
        off_grid = dict(original[-1], time=original[-1]['time'] + 1)
        for rows, reason in ((original[:-1], 'stale'), (original[:-3] + original[-2:], 'missing'),
                             (original + original[-1:], 'strictly ascending'),
                             (original[:-1] + [invalid_price], 'invalid OHLC'),
                             (original[:-1] + [off_grid], 'M5 grid')):
            with self.subTest(reason=reason):
                self.api.rows = rows
                with self.assertRaisesRegex(ValueError, reason):
                    self.feed.snapshot('XAUUSD')
                self.assertEqual(self.api.calls[-1], ('shutdown',))

    def test_xm_clock_offset_requires_a_matching_recent_tick_and_normalizes_bars(self):
        from forexlab.mt5_readonly import MT5ReadOnly
        self.api.account.server = 'XMGlobal-MT5 9'
        self.api.symbol = SimpleNamespace(name='GOLD.i#', currency_profit='USD')
        now = ANCHOR + timedelta(minutes=6)
        source_time = int((now + timedelta(hours=2)).timestamp())
        self.api.rows = [dict(row, time=row['time'] + 7200) for row in self.api.rows]
        feed = MT5ReadOnly(self.api, self.exe, 654321, 'XMGlobal-MT5 9', clock=lambda: now)
        self.api.symbol_info_tick = lambda name: SimpleNamespace(time=source_time, time_msc=source_time * 1000)
        report = feed.inspect('XAUUSD', broker_symbol='GOLD.i#', broker_utc_offset_minutes=120)
        self.assertEqual(report['broker_utc_offset_minutes'], 120)
        self.assertEqual(report['signals'][0].time, ANCHOR + timedelta(minutes=5))
        self.assertFalse(report['execution']['real_orders_enabled'])
        self.api.symbol_info_tick = lambda name: SimpleNamespace(time=source_time - 60, time_msc=(source_time - 60) * 1000)
        report = feed.inspect('XAUUSD', broker_symbol='GOLD.i#', broker_utc_offset_minutes=120)
        self.assertEqual(report['execution']['state'], 'data_unavailable')
        self.assertIn('tick', report['decision'].reason)
        self.assertEqual(report['signals'], [])

    def test_offset_is_not_allowed_for_unverified_server_or_value(self):
        with self.assertRaisesRegex(ValueError, 'UTC offset'):
            self.feed.inspect('XAUUSD', broker_utc_offset_minutes=120)
        self.assertEqual(self.api.calls, [])
        self.feed._server = 'XMGlobal-MT5 9'
        with self.assertRaisesRegex(ValueError, 'UTC offset'):
            self.feed.inspect('XAUUSD', broker_symbol='GOLD.i#', broker_utc_offset_minutes=60)
        self.assertEqual(self.api.calls, [])

    def test_xm_gold_mapping_is_explicit_and_preserves_profile(self):
        from forexlab.mt5_readonly import MT5ReadOnly
        self.api.account.server = 'XMGlobal-MT5 9'
        self.api.symbol = SimpleNamespace(name='GOLD.i#', currency_profit='USD')
        feed = MT5ReadOnly(self.api, self.exe, 654321, 'XMGlobal-MT5 9',
                           clock=lambda: ANCHOR + timedelta(minutes=6))
        report = feed.inspect('XAUUSD', broker_symbol='GOLD.i#')
        self.assertEqual(report['symbol'], 'XAUUSD')
        self.assertEqual(report['broker_symbol'], 'GOLD.i#')
        self.assertIn(('GOLD.i#', 5, 1, 48), self.api.calls)
        self.assertEqual(report['decision'].state, 'market_candidate')
        self.assertFalse(report['execution']['real_orders_enabled'])

    def test_alias_not_allowed_on_an_unverified_server_or_wrong_profile(self):
        for symbol, alias in (('XAUUSD', 'GOLD.i#'), ('BTCUSD', 'BTCUSD#'),
                              ('XAUUSD', 'GOLD24-7.i#')):
            with self.subTest(alias=alias), self.assertRaisesRegex(ValueError, 'allowlisted'):
                self.feed.inspect(symbol, broker_symbol=alias)
        self.assertEqual(self.api.calls, [])

    def test_stale_feed_inspection_still_reports_verified_read_only_connection(self):
        from forexlab.report import monitor_html
        self.api.rows = self.api.rows[:-1]
        report = self.feed.inspect('XAUUSD')
        self.assertEqual(report['execution']['state'], 'data_unavailable')
        self.assertEqual(report['broker_symbol'], 'XAUUSD')
        self.assertIn('stale', report['decision'].reason)
        self.assertEqual(report['signals'], [])
        self.assertEqual(report['trades'], [])
        html = monitor_html(report)
        self.assertIn('Broker symbol: XAUUSD', html)
        self.assertIn('MT5 demo identity verified', html)

    def test_future_bar_status_distinguishes_clock_mismatch_from_stale_data(self):
        latest = self.api.rows[-1]
        self.api.rows[-1] = dict(latest, time=latest['time'] + 300)
        report = self.feed.inspect('XAUUSD')
        self.assertIn('ahead of the expected UTC bar', report['decision'].reason)
        self.assertNotIn('stale', report['decision'].reason)

    def test_account_failure_does_not_return_connection_report(self):
        self.api.account.trade_mode = 2
        with self.assertRaisesRegex(ValueError, 'not demo'):
            self.feed.inspect('XAUUSD')

    def btc_feed(self, anchor):
        from forexlab.mt5_readonly import MT5ReadOnly

        self.api.symbol.name = 'BTCUSD'
        self.api.rows = [dict(time=int(b.time.timestamp()), open=b.open, high=b.high, low=b.low, close=b.close)
                         for b in btc_scenario(anchor)[:-1]]
        return MT5ReadOnly(self.api, self.exe, 654321, 'Private-Example',
                           clock=lambda: anchor + timedelta(minutes=6))

    def test_btc_adapter_analyzes_only_weekend_session_with_exact_symbol(self):
        from forexlab.mt5_readonly import analyze_snapshot

        for anchor, allowed in ((SATURDAY, True), (SUNDAY.replace(hour=22), True),
                                (SUNDAY.replace(hour=23), False), (SUNDAY + timedelta(days=1), False),
                                (SATURDAY - timedelta(hours=1), False)):
            with self.subTest(anchor=anchor):
                self.api.calls.clear()
                snapshot = self.btc_feed(anchor).snapshot('BTCUSD')
                report = analyze_snapshot(snapshot)
                self.assertEqual((report['symbol'], report['price_unit']), ('BTCUSD', 'USD per BTC'))
                self.assertFalse(report['execution']['real_orders_enabled'])
                self.assertEqual(report['trades'], [])
                self.assertIn(('BTCUSD', 5, 1, 48), self.api.calls)
                self.assertNotIn(('symbol', 'XAUUSD'), self.api.calls)
                self.assertEqual(self.api.calls[-1], ('shutdown',))
                if allowed:
                    self.assertEqual(report['decision'].state, 'market_candidate')
                    self.assertEqual([s.side for s in report['signals']], ['long'])
                else:
                    self.assertEqual(report['decision'].reason, 'outside_session')
                    self.assertEqual(report['signals'], [])

    def test_btc_adapter_rejects_gapped_stale_or_invalid_feed(self):
        feed = self.btc_feed(SATURDAY)
        rows = self.api.rows
        for altered, reason in ((rows[1:], 'missing'), (rows[:-2] + rows[-1:], 'missing'),
                                (rows[:-1], 'stale'), (rows[:-1] + [dict(rows[-1], low='NaN')], 'invalid OHLC')):
            with self.subTest(reason=reason, rows=len(altered)), self.assertRaisesRegex(ValueError, reason):
                self.api.rows = altered
                feed.snapshot('BTCUSD')

    def test_btc_adapter_rejects_aliases_and_broker_symbol_mismatch_without_fallback(self):
        feed = self.btc_feed(SATURDAY)
        for bad in ('BTCUSDm', 'btcusd', 'BTCUSD ', 'EURUSD'):
            with self.subTest(symbol=bad), self.assertRaisesRegex(ValueError, 'exact symbol'):
                feed.snapshot(bad)
        self.assertEqual(self.api.calls, [])
        for actual in ('BTCUSD.a', 'XAUUSD', None):
            with self.subTest(actual=actual):
                self.api.calls.clear()
                self.api.symbol.name = actual
                with self.assertRaisesRegex(ValueError, 'exact symbol BTCUSD is not available'):
                    feed.snapshot('BTCUSD')
                self.assertIn(('symbol', 'BTCUSD'), self.api.calls)
                self.assertNotIn(('symbol', 'XAUUSD'), self.api.calls)
                self.assertNotIn(('BTCUSD', 5, 1, 48), self.api.calls)
                self.assertEqual(self.api.calls[-1], ('shutdown',))

    def test_btc_adapter_keeps_readonly_account_safety_gates(self):
        feed = self.btc_feed(SATURDAY)
        for obj, field, value, reason in ((self.api.terminal, 'tradeapi_disabled', False, 'disabled'),
                                          (self.api.account, 'trade_mode', 2, 'not demo')):
            with self.subTest(field=field):
                self.api.calls.clear()
                old = getattr(obj, field)
                setattr(obj, field, value)
                try:
                    with self.assertRaisesRegex(ValueError, reason):
                        feed.snapshot('BTCUSD')
                    self.assertNotIn(('symbol', 'BTCUSD'), self.api.calls)
                    self.assertEqual(self.api.calls[-1], ('shutdown',))
                finally:
                    setattr(obj, field, old)
