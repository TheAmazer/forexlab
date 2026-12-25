from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal as D
from pathlib import Path
from types import SimpleNamespace
import unittest

from forexlab.demo import demo_bars
from forexlab.signal import STEP

INSTALL = Path.cwd() / 'injected-demo-install'
DATA_DIR = Path.cwd() / 'injected-demo-profile'


class BrokerDouble:
    ACCOUNT_TRADE_MODE_DEMO = 0
    TIMEFRAME_M5 = 5
    TRADE_ACTION_DEAL = 1
    ORDER_TYPE_BUY = 0
    ORDER_TYPE_SELL = 1
    ORDER_FILLING_FOK = 0

    def __init__(self):
        self.calls = []
        self.terminal = SimpleNamespace(path=str(INSTALL), data_path=str(DATA_DIR),
                                        connected=True, trade_allowed=True, tradeapi_disabled=False)
        self.account = SimpleNamespace(login=42, server='Example-Server', trade_mode=0, margin_mode=2,
                                       trade_allowed=True, trade_expert=True, currency='USD', equity=10000)
        self.positions = self.orders = ()
        self.info = SimpleNamespace(name='XAUUSD', custom=False, select=True, trade_mode=4,
                                    trade_exemode=2, filling_mode=3, order_mode=49,
                                    point=0.01, trade_tick_size=0.05, trade_contract_size=80,
                                    volume_min=0.03, volume_step=0.01, volume_max=5, volume_limit=0,
                                    trade_stops_level=10, trade_freeze_level=10)
        self.check_result = dict(retcode=0, equity=9999, margin=40, margin_free=9959, margin_level=24997.5)
        self.use_scenario('XAUUSD', 0)

    def use_scenario(self, symbol, direction):
        bars = demo_bars(symbol=symbol)
        window = bars[:37] if direction == 0 else bars[-38:-1]
        self.signal_close = window[-1].time + STEP
        self.now = self.signal_close + timedelta(seconds=2)
        self.info.name = symbol
        quotes = {('XAUUSD', 0): (2302.3, 2302.5), ('XAUUSD', 1): (2305.5, 2305.7),
                  ('BTCUSD', 0): (100092, 100100), ('BTCUSD', 1): (100220, 100228)}
        bid, ask = quotes[symbol, direction]
        self.tick = SimpleNamespace(bid=bid, ask=ask, time_msc=int(self.now.timestamp() * 1000) - 200)
        self.rows = [dict(time=int(b.time.timestamp()), open=b.open, high=b.high, low=b.low, close=b.close)
                     for b in window]

    def terminal_info(self):
        self.calls.append(('terminal',))
        return self.terminal

    def account_info(self):
        self.calls.append(('account',))
        return self.account

    def positions_get(self):
        self.calls.append(('positions',))
        return self.positions

    def orders_get(self):
        self.calls.append(('orders',))
        return self.orders

    def symbol_info(self, symbol):
        self.calls.append(('symbol', symbol))
        return self.info

    def copy_rates_from_pos(self, *args):
        self.calls.append(('bars', *args))
        return self.rows

    def symbol_info_tick(self, symbol):
        self.calls.append(('tick', symbol))
        return self.tick

    def order_calc_profit(self, side, symbol, volume, price_open, price_close):
        self.calls.append(('profit', side, symbol, volume, price_open, price_close))
        sign = 1 if side == self.ORDER_TYPE_BUY else -1
        return (D(str(price_close)) - D(str(price_open))) * D(str(volume)) * D('80') * sign

    def order_check(self, request):
        self.calls.append(('check', request.copy()))
        return SimpleNamespace(**self.check_result, request=SimpleNamespace(**request))


class DemoPreflightTests(unittest.TestCase):
    def setUp(self):
        from forexlab.mt5_preflight import AccountRiskBudget, DemoIdentity, PreflightPolicy

        self.api = BrokerDouble()
        self.expected = DemoIdentity(INSTALL, DATA_DIR, 42, 'Example-Server')
        self.policy = PreflightPolicy(max_spread=D('0.40'), entry_slippage_ticks=2, exit_slippage_ticks=1,
                                      round_trip_fee_per_lot=D('5'), cash_reserve=D('0.25'))
        self.budget = AccountRiskBudget(42, 'Example-Server', 'USD', self.api.now.date(), D('15'))
        self.budget_calls = []

    def budget_for(self, identity, currency, now):
        self.budget_calls.append((identity, currency, now))
        return self.budget

    def check(self, symbol=None, **kwargs):
        from forexlab.mt5_preflight import preflight_demo_entry

        args = dict(expected=self.expected, budget_for=self.budget_for, policy=self.policy,
                    clock=lambda: self.api.now, symbol=self.api.info.name if symbol is None else symbol)
        return preflight_demo_entry(self.api, **(args | kwargs))

    def test_market_buy_checks_broker_minimum_with_adverse_all_in_risk_and_attached_protection(self):
        result = self.check()
        self.assertEqual(result.signal.time, self.api.signal_close)
        self.assertEqual(result.signal.side, 'long')
        self.assertEqual(dict(result.request), {'action': 1, 'symbol': 'XAUUSD', 'volume': 0.03,
                                              'type': 0, 'sl': 2300.25, 'tp': 2308.0, 'type_filling': 0})
        self.assertIn(('bars', 'XAUUSD', 5, 1, 48), self.api.calls)
        self.assertIn(('profit', 0, 'XAUUSD', 0.03, 2302.6, 2300.2), self.api.calls)
        self.assertEqual(result.risk, D('6.16'))
        self.assertEqual(result.tier_fraction, D('0.005'))
        self.assertEqual(result.budget, D('15'))
        self.assertIn(('check', dict(result.request)), self.api.calls)
        self.assertEqual(self.budget_calls, [(self.expected, 'USD', self.api.now)])
        with self.assertRaises(TypeError):
            result.request['volume'] = 0.06

    def test_refuses_wrong_terminal_account_type_or_permissions_before_market_reads(self):
        cases = {
            'terminal': {'path': 'D:/Other/Install', 'data_path': 'D:/Other/Profile',
                         'connected': False, 'trade_allowed': False, 'tradeapi_disabled': True},
            'account': {'login': '42', 'server': 'example-server', 'trade_mode': 2, 'margin_mode': 0,
                        'trade_allowed': False, 'trade_expert': None, 'currency': '', 'equity': float('inf')},
        }
        for group, fields in cases.items():
            obj = getattr(self.api, group)
            for field, bad in fields.items():
                with self.subTest(group=group, field=field):
                    old = getattr(obj, field)
                    setattr(obj, field, bad)
                    self.api.calls.clear()
                    with self.assertRaises(ValueError):
                        self.check()
                    self.assertFalse(any(call[0] in ('symbol', 'bars', 'profit', 'check')
                                         for call in self.api.calls))
                    setattr(obj, field, old)
        self.assertEqual(self.budget_calls, [])

    def test_demo_named_server_does_not_allow_real_contest_or_missing_trade_mode(self):
        self.api.account.server = 'Has-Demo-In-Name'
        self.expected = replace(self.expected, server=self.api.account.server)
        for mode in (1, 2, False, None):
            with self.subTest(mode=mode), self.assertRaisesRegex(ValueError, 'not demo'):
                self.api.account.trade_mode = mode
                self.check()
        self.api.account.trade_mode = 0
        self.api.ACCOUNT_TRADE_MODE_DEMO = None
        with self.assertRaisesRegex(ValueError, 'not demo'):
            self.check()

    def test_requires_confirmed_flat_whole_account_not_just_selected_symbol(self):
        for field in ('positions', 'orders'):
            for state in ((SimpleNamespace(symbol='EURUSD'),), None, False):
                with self.subTest(field=field, state=state):
                    setattr(self.api, field, state)
                    with self.assertRaisesRegex(ValueError, 'whole account'):
                        self.check()
                    setattr(self.api, field, ())
        self.assertNotIn('check', [call[0] for call in self.api.calls])

    def test_refuses_aliases_and_outside_exact_utc_entry_schedule_before_market_reads(self):
        for symbol, now, reason in (
                ('xauusd', self.api.now, 'exact symbol'), ('BTCUSD.a', self.api.now, 'exact symbol'),
                ('XAUUSD', datetime(2025, 1, 11, 7, 5, tzinfo=timezone.utc), 'schedule'),
                ('XAUUSD', datetime(2025, 1, 6, 16, 5, tzinfo=timezone.utc), 'schedule'),
                ('BTCUSD', datetime(2025, 1, 12, 23, 5, tzinfo=timezone.utc), 'schedule'),
                ('BTCUSD', datetime(2025, 1, 13, 0, 5, tzinfo=timezone.utc), 'schedule'),
                ('BTCUSD', datetime(2025, 1, 10, 23, 5, tzinfo=timezone.utc), 'schedule'),
                ('XAUUSD', datetime(2025, 1, 6, 7, 0, tzinfo=timezone.utc), 'schedule'),
                ('XAUUSD', datetime(2025, 1, 6, 7, 5), 'UTC')):
            with self.subTest(symbol=symbol, now=now):
                self.api.now = now
                with self.assertRaisesRegex(ValueError, reason):
                    self.check(symbol)
        self.assertFalse(any(call[0] in ('symbol', 'bars', 'tick', 'check') for call in self.api.calls))

    def test_requires_current_candidate_and_complete_closed_data(self):
        initial_rows, initial_time = self.api.rows, self.api.now
        self.api.now += STEP
        self.api.rows = initial_rows + [dict(initial_rows[-1], time=initial_rows[-1]['time'] + 300)]
        with self.assertRaisesRegex(ValueError, 'no longer current'):
            self.check()
        self.api.now = initial_time
        for rows, reason in ((initial_rows[:-1], 'stale'), (initial_rows[1:], 'missing'),
                             (initial_rows + initial_rows[-1:], 'strictly ascending'),
                             (initial_rows[:-1] + [dict(initial_rows[-1], low=D('NaN'))], 'invalid OHLC'),
                             (initial_rows[:-1] + [dict(initial_rows[-1], low=D('2302'))], 'strategy candidate')):
            with self.subTest(reason=reason), self.assertRaisesRegex(ValueError, reason):
                self.api.rows = rows
                self.check()
        self.assertFalse(any(call[0] in ('profit', 'check') for call in self.api.calls))

    def test_requires_a_reconciled_account_day_currency_budget_from_provider(self):
        original = self.budget
        for budget in (None, replace(original, login=43), replace(original, server='Other'),
                       replace(original, utc_day=original.utc_day - timedelta(days=1)),
                       replace(original, currency='EUR'), replace(original, remaining=D('NaN')),
                       replace(original, remaining=D('0'))):
            with self.subTest(budget=budget), self.assertRaisesRegex(ValueError, 'account-wide budget'):
                self.budget = budget
                self.check()
        with self.assertRaisesRegex(ValueError, 'account-wide budget'):
            self.check(budget_for=None)

        def history_unavailable(*args):
            raise RuntimeError('do not expose history/provider internals')

        with self.assertRaisesRegex(ValueError, 'account-wide budget'):
            self.check(budget_for=history_unavailable)
        self.assertFalse(any(call[0] in ('profit', 'check') for call in self.api.calls))

    def test_minimum_lot_must_fit_both_independent_limits_including_reserve(self):
        self.budget = replace(self.budget, remaining=D('6.15'))
        with self.assertRaisesRegex(ValueError, 'minimum lot exceeds'):
            self.check()
        self.budget = replace(self.budget, remaining=D('100'))
        self.api.account.equity = 1231  # The 0.5% strategy tier limits risk to 6.155.
        with self.assertRaisesRegex(ValueError, 'minimum lot exceeds'):
            self.check()
        self.assertNotIn('check', [call[0] for call in self.api.calls])
        self.api.account.equity = 1232
        result = self.check()
        self.assertEqual(result.budget, result.risk)

    def test_rejects_bad_symbol_and_missing_or_inconsistent_broker_specification(self):
        cases = {'name': 'XAUUSD.a', 'custom': True, 'select': False, 'trade_mode': 3,
                 'order_mode': 17, 'trade_tick_size': 0, 'point': None, 'trade_contract_size': -80,
                 'volume_min': 0.035, 'volume_step': 0, 'volume_max': 0.02, 'volume_limit': 0.02,
                 'trade_stops_level': None, 'trade_freeze_level': -1}
        for field, bad in cases.items():
            with self.subTest(field=field):
                old = getattr(self.api.info, field)
                setattr(self.api.info, field, bad)
                with self.assertRaises(ValueError):
                    self.check('XAUUSD')
                setattr(self.api.info, field, old)
        self.assertFalse(any(call[0] in ('profit', 'check') for call in self.api.calls))

    def test_rejects_bad_or_noncurrent_quotes_and_prices_outside_broker_tick_grid(self):
        fresh = self.api.tick.time_msc
        for field, bad in (('time_msc', None), ('time_msc', fresh - 7000), ('time_msc', fresh - 2000),
                           ('time_msc', fresh + 1000), ('bid', float('nan')), ('bid', 0), ('bid', 2302.6),
                           ('ask', 2302.3), ('ask', 2302.71), ('ask', 2302.75)):
            with self.subTest(field=field, bad=bad), self.assertRaises(ValueError):
                old = getattr(self.api.tick, field)
                setattr(self.api.tick, field, bad)
                try:
                    self.check()
                finally:
                    setattr(self.api.tick, field, old)
        self.api.info.trade_tick_size = 0.10  # Bid/ask align, attached long stop 2300.25 does not.
        with self.assertRaisesRegex(ValueError, 'tick grid'):
            self.check()
        self.assertFalse(any(call[0] in ('profit', 'check') for call in self.api.calls))

    def test_keeps_protection_and_strategy_geometry_instead_of_moving_levels_to_fit(self):
        self.api.info.trade_stops_level = 210  # Bid-stop is 2.05, even though ask-stop is 2.25.
        with self.assertRaisesRegex(ValueError, 'stop or target distance'):
            self.check()
        self.api.info.trade_stops_level = 0
        self.api.info.trade_freeze_level = 210
        with self.assertRaisesRegex(ValueError, 'stop or target distance'):
            self.check()
        self.api.info.trade_freeze_level = 0
        for bid, ask, reason in ((2305.0, 2305.2, 'gross reward/risk'), (2301.0, 2301.2, 'prior range')):
            self.api.tick.bid, self.api.tick.ask = bid, ask
            with self.subTest(bid=bid), self.assertRaisesRegex(ValueError, reason):
                self.check()
        self.api.rows[-13]['high'] = D('2323.00')  # Widen H without changing the near-edge setup.
        self.api.tick.bid, self.api.tick.ask = 2313.0, 2313.2
        with self.assertRaisesRegex(ValueError, 'strategy stop distance'):
            self.check()
        self.assertFalse(any(call[0] in ('profit', 'check') for call in self.api.calls))

    def test_requires_valid_explicit_risk_and_quote_assumptions(self):
        for changes in ({'max_spread': D('NaN')}, {'entry_slippage_ticks': 0}, {'exit_slippage_ticks': 1.5},
                        {'round_trip_fee_per_lot': D('-1')}, {'cash_reserve': D('0')},
                        {'max_tick_age': timedelta(minutes=5)}):
            with self.subTest(changes=changes), self.assertRaisesRegex(ValueError, 'policy'):
                self.check(policy=replace(self.policy, **changes))
        self.assertFalse(any(call[0] in ('profit', 'check') for call in self.api.calls))

    def test_checks_weekend_btc_short_and_sizes_in_actual_account_currency(self):
        self.api.use_scenario('BTCUSD', 1)
        self.api.account.currency, self.api.account.equity = 'EUR', 100000
        self.budget = replace(self.budget, currency='EUR', remaining=D('500'), utc_day=self.api.now.date())
        result = self.check('BTCUSD', policy=replace(self.policy, max_spread=D('12')))
        self.assertEqual((result.signal.side, result.currency), ('short', 'EUR'))
        self.assertIn(('profit', 1, 'BTCUSD', 0.03, 100219.9, 100305.05), self.api.calls)
        self.assertEqual((result.request['sl'], result.request['tp']), (100305.0, 100000.0))
        self.assertFalse(any('XAUUSD' in call for call in self.api.calls))

    def test_fok_execution_mode_uses_capability_bits_and_documented_request_shape(self):
        for execution, flags, priced in ((0, 0, True), (1, 2, True), (2, 3, False), (3, 1, False)):
            with self.subTest(execution=execution):
                self.api.info.trade_exemode, self.api.info.filling_mode = execution, flags
                req = self.check().request
                self.assertEqual(req['type_filling'], 0)  # Request enum != symbol FOK capability bit (1).
                if priced:
                    self.assertEqual((req['price'], req['deviation']), (2302.5, 10))
                else:
                    self.assertNotIn('price', req)
                    self.assertNotIn('deviation', req)
        self.api.calls.clear()
        for execution, flags in ((2, 2), (3, 0), (4, 1), (None, 1), (2, -1), (1, None)):
            with self.subTest(execution=execution, flags=flags), self.assertRaisesRegex(ValueError, 'FOK|execution'):
                self.api.info.trade_exemode, self.api.info.filling_mode = execution, flags
                self.check()
        self.assertFalse(any(call[0] in ('profit', 'check') for call in self.api.calls))

    def test_missing_or_wrong_binding_constants_do_not_fall_back_to_default_requests(self):
        for name, bad in (('TIMEFRAME_M5', None), ('ORDER_FILLING_FOK', 1),
                          ('ORDER_TYPE_BUY', False), ('TRADE_ACTION_DEAL', 5)):
            with self.subTest(name=name):
                setattr(self.api, name, bad)
                with self.assertRaisesRegex(ValueError, 'binding'):
                    self.check()
                delattr(self.api, name)
        self.assertNotIn('check', [call[0] for call in self.api.calls])

    def test_requires_broker_profit_with_correct_sign_and_a_positive_net_tier(self):
        profit = self.api.order_calc_profit
        for reply in (None, 0, 5, float('-inf')):
            with self.subTest(reply=reply), self.assertRaisesRegex(ValueError, 'order_calc_profit'):
                self.api.order_calc_profit = lambda *args: reply
                self.check()
        self.api.order_calc_profit = lambda *args: -abs(profit(*args))
        with self.assertRaisesRegex(ValueError, 'order_calc_profit'):
            self.check()
        self.api.order_calc_profit = profit
        with self.assertRaisesRegex(ValueError, 'net planned reward/risk'):
            self.check(policy=replace(self.policy, cash_reserve=D('5')))
        self.assertNotIn('check', [call[0] for call in self.api.calls])

    def test_requires_successful_check_retcode_echo_and_conservative_projected_margin(self):
        for field, value, reason in (('retcode', 10009, 'order_check'), ('retcode', False, 'order_check'),
                                     ('equity', 0, 'margin'), ('margin', 0, 'margin'),
                                     ('margin_free', 3999, 'margin'), ('margin_level', 199, 'margin'),
                                     ('margin_free', float('nan'), 'margin'), ('margin_level', None, 'margin')):
            with self.subTest(field=field, value=value):
                old = self.api.check_result[field]
                self.api.check_result[field] = value
                with self.assertRaisesRegex(ValueError, reason):
                    self.check()
                self.api.check_result[field] = old

        good_check = self.api.order_check
        for field, value in (('volume', 0.01), ('type_filling', 1), ('sl', 0), ('price', 2302.5), ('position', 11)):
            def corrupt_echo(req):
                result = good_check(req)
                setattr(result.request, field, value)
                return result

            with self.subTest(field=field), self.assertRaisesRegex(ValueError, 'echo'):
                self.api.order_check = corrupt_echo
                self.check()
        with self.assertRaisesRegex(ValueError, 'order_check'):
            self.api.order_check = lambda req: None
            self.check()
        with self.assertRaisesRegex(ValueError, 'order_check'):
            self.api.order_check = None
            self.check()

    def test_rejects_identity_exposure_or_quote_expiration_during_preflight(self):
        check = self.api.order_check
        profit = self.api.order_calc_profit

        def switch_during_pricing(*args):
            self.api.account.login = 43
            return profit(*args)

        self.api.order_calc_profit = switch_during_pricing
        with self.assertRaisesRegex(ValueError, 'identity'):
            self.check()
        self.assertNotIn('check', [call[0] for call in self.api.calls])
        self.api.account.login = 42
        self.api.order_calc_profit = profit

        def expose_during_check(request):
            self.api.orders = (SimpleNamespace(symbol='EURUSD'),)
            return check(request)

        self.api.order_check = expose_during_check
        with self.assertRaisesRegex(ValueError, 'whole account'):
            self.check()
        self.api.orders = ()

        def expire_during_check(request):
            self.api.now += timedelta(seconds=6)
            return check(request)

        self.api.order_check = expire_during_check
        with self.assertRaisesRegex(ValueError, 'stale'):
            self.check()

    def test_invalid_symbol_and_missing_api_method_have_a_uniform_preflight_error(self):
        from forexlab.mt5_preflight import PreflightError

        with self.assertRaisesRegex(PreflightError, 'exact symbol'):
            self.check('XAUUSD.a')
        self.assertEqual(self.api.calls, [])
        self.api.order_calc_profit = None
        with self.assertRaisesRegex(PreflightError, 'order_calc_profit unavailable'):
            self.check()