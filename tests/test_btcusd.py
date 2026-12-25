import csv
from datetime import datetime, timedelta, timezone
from decimal import Decimal as D
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from forexlab.replay import replay
from forexlab.signal import Bar, STEP, make_setup
from tests import test_cli
from tests.test_replay import target_bar
from tests.test_signal import ANCHOR, history, sweep

SATURDAY = datetime(2025, 1, 11, tzinfo=timezone.utc)
SUNDAY = SATURDAY + timedelta(days=1)


def btc_bar(b, anchor):
    return Bar(anchor + (b.time - ANCHOR),
               *(D('100000') + (p - D('2300')) * 40 for p in (b.open, b.high, b.low, b.close)))


def btc_scenario(anchor=SATURDAY):
    return [btc_bar(b, anchor) for b in history() + [sweep(), target_bar()]]


def csv_rows(path, bars, symbol='BTCUSD'):
    with path.open('w', encoding='utf-8', newline='') as out:
        writer = csv.writer(out)
        writer.writerow(('symbol', 'time', 'open', 'high', 'low', 'close'))
        for bar in bars:
            writer.writerow((symbol, bar.time.isoformat(), bar.open, bar.high, bar.low, bar.close))


class BTCReplayTests(unittest.TestCase):
    run_cli = test_cli.CLITests.run_cli

    def test_midnight_exit_uses_candle_date_and_rolls_equity_before_fills(self):
        from forexlab.report import replay_report

        anchor = SATURDAY.replace(hour=23)
        entry = anchor.replace(minute=55)
        warm = (btc_scenario(anchor)[:-2]
                + [Bar(anchor + i * STEP, '100160', '100220', '100140', '100190') for i in range(10)]
                + [btc_bar(sweep(10), anchor)])
        for exit_at_midnight in (False, True):
            with self.subTest(exit_at_midnight=exit_at_midnight):
                quiet = Bar(entry, '100100', '100220', '100060', '100160')
                stop = Bar(entry + (STEP if exit_at_midnight else 0 * STEP),
                           '100100', '100220', '100000', '100160')
                tails = [quiet, stop] if exit_at_midnight else [stop, Bar(SUNDAY, '100160', '100220', '100140', '100190')]
                result = replay(warm + tails, symbol='BTCUSD')
                trade, = result.trades
                self.assertEqual((trade.exit_bar_open, trade.reason, trade.net_usd), (stop.time, 'stop', D('-50')))
                days = replay_report(result, 'synthetic_demo')['risk']['utc_days']
                self.assertEqual([day['utc_date'] for day in days], [SATURDAY.date(), SUNDAY.date()])
                self.assertEqual([day['loss_used_usd'] for day in days], [D('0'), D('50')] if exit_at_midnight
                                 else [D('50'), D('0')])
                self.assertEqual(days[1]['starting_equity_usd'], D('10000') if exit_at_midnight else D('9950'))
                self.assertEqual(days[0]['open_reserved_usd'], D('50') if exit_at_midnight else D('0'))
                self.assertEqual(days[1]['open_reserved_usd'], D('0'))

    def test_saturday_csv_uses_btc_signal_cost_and_sizing_units(self):
        with TemporaryDirectory() as directory:
            prices = Path(directory) / 'btc.csv'
            csv_rows(prices, btc_scenario())
            result = self.run_cli('replay', prices, '--symbol', 'BTCUSD', '--synthetic')
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual((report['symbol'], report['price_unit']), ('BTCUSD', 'USD per BTC'))
        self.assertEqual(report['source'], 'synthetic_csv')
        trade, = report['trades']
        self.assertEqual((trade['signal']['anchor'], trade['signal']['side']),
                         ('2025-01-11T00:00:00Z', 'long'))  # Friday closed warmup, Saturday entry
        self.assertEqual((D(trade['entry']), D(trade['signal']['stop']), D(trade['exit'])),
                         (D('100100'), D('100015'), D('100320')))
        self.assertEqual((D(trade['lots']), D(trade['initial_risk_usd']), D(trade['cost_usd']), D(trade['net_usd'])),
                         (D('0.50'), D('50'), D('7.50'), D('102.50')))
        model = report['replay_model']
        self.assertEqual((model['illustrative_btc_per_lot'], model['illustrative_lot_step'],
                          model['round_trip_price_cost']), ('1', '0.01', '15'))
        self.assertNotIn('illustrative_ounces_per_lot', model)

    def test_signal_and_replay_anchor_schedule(self):
        for day, hour, allowed in ((-1, 23, False), (0, 0, True), (0, 23, True),
                                   (1, 0, True), (1, 22, True), (1, 23, False), (2, 0, False), (4, 7, False)):
            anchor = SATURDAY + timedelta(days=day, hours=hour)
            with self.subTest(anchor=anchor):
                bars = btc_scenario(anchor)
                _, reason = make_setup(anchor, {b.time: b for b in bars[:-2]}, symbol='BTCUSD')
                self.assertEqual(reason, 'armed' if allowed else 'outside_session')
                result = replay(bars, symbol='BTCUSD')
                self.assertEqual([s.anchor for s in result.signals], [anchor] if allowed else [])
                self.assertEqual(len(result.trades), int(allowed))

    def test_latest_sunday_entry_times_out_at_2355(self):
        anchor = SUNDAY.replace(hour=22)
        sweep_bar = btc_bar(sweep(10), anchor)
        entry = anchor.replace(minute=55)
        quiet = [Bar(entry + i * STEP, '100100', '100220', '100060', '100160') for i in range(14)]
        # The following 23:55 candle crosses both levels intrabar, but the 12-bar time stop uses its open.
        quiet[12] = Bar(quiet[12].time, '100120', '100400', '100000', '100110')
        bars = (btc_scenario(anchor)[:-2]
                + [Bar(anchor + i * STEP, '100160', '100220', '100140', '100190') for i in range(10)]
                + [sweep_bar] + quiet)
        trade, = replay(bars, symbol='BTCUSD').trades
        self.assertEqual(trade.entry_time, SUNDAY.replace(hour=22, minute=55))
        self.assertEqual((trade.exit_bar_open, trade.reason, trade.exit),
                         (SUNDAY.replace(hour=23, minute=55), 'time_exit', D('100120')))
        for failed in (bars[:-2] + bars[-1:],  # Missing time-exit bar, then Monday prints
                       bars[:-2] + [Bar(quiet[12].time, '100120', '100110', '100060', '100110')] + bars[-1:]):
            with self.subTest(exit_bar_available=False, rows=len(failed)):
                result = replay(failed, symbol='BTCUSD')
                self.assertEqual(result.trades, [])
                self.assertEqual(result.unresolved.entry_time, entry)
                self.assertEqual(result.equity, D('10000'))

    def test_missing_or_invalid_friday_warmup_cannot_arm_saturday(self):
        bars = btc_scenario()
        for bad in (bars[1:], [Bar(bars[0].time, 'NaN', '100220', '100140', '100190'), *bars[1:]]):
            with self.subTest(rows=len(bad)):
                result = replay(bad, symbol='BTCUSD')
                self.assertEqual(result.signals, [])
                self.assertEqual(result.events[-1].reason, 'invalid_or_missing_lookback')

    def test_csv_rejects_mismatched_mixed_or_unauthorized_symbols(self):
        with TemporaryDirectory() as directory:
            prices = Path(directory) / 'btc.csv'
            known = 'BTCUSD,2025-01-11T00:00:00Z,100100,100200,100000,100150\n'
            mismatched = known.replace('BTCUSD', 'XAUUSD')
            mixed = known + mismatched.replace('T00:00:', 'T00:05:')
            cases = [('XAUUSD', known), ('BTCUSD', mismatched), ('BTCUSD', mixed)]
            cases.extend(('BTCUSD', known.replace('BTCUSD', alias))
                         for alias in ('EURUSD', 'BTCUSDm', 'btcusd', 'BTCUSD ', ''))
            for selected, body in cases:
                with self.subTest(selected=selected, body=body):
                    prices.write_text('symbol,time,open,high,low,close\n' + body, encoding='utf-8')
                    out = self.run_cli('replay', prices, '--symbol', selected)
                    self.assertEqual(out.returncode, 2)
                    self.assertIn(f'exact symbol {selected}', out.stderr)
                    self.assertEqual(out.stdout, '')
            csv_rows(prices, btc_scenario())
            out = self.run_cli('replay', prices)  # No symbol auto-detection or fallback.
            self.assertEqual(out.returncode, 2)
            self.assertIn('exact symbol XAUUSD', out.stderr)

    def test_btc_bad_csv_rows_fail_closed(self):
        with TemporaryDirectory() as directory:
            prices = Path(directory) / 'btc.csv'
            csv_rows(prices, btc_scenario())
            valid = prices.read_text(encoding='utf-8')
            for bad, reason in ((valid.replace('T00:00:00', 'T00:01:00'), 'M5 grid'),
                                (valid + valid.splitlines()[-1] + '\n', 'strictly ascending'),
                                (valid + 'BTCUSD,2025-01-11T00:10:00Z,100100,100200,100000\n', 'wrong number')):
                with self.subTest(reason=reason):
                    prices.write_text(bad, encoding='utf-8')
                    out = self.run_cli('replay', prices, '--symbol', 'BTCUSD')
                    self.assertEqual(out.returncode, 2)
                    self.assertIn(reason, out.stderr)
            # Invalid OHLC is preserved as an outage rather than creating an executable price.
            prior = btc_scenario()
            prior[-1] = Bar(prior[-1].time, 'NaN', '100500', '100000', '100400')
            csv_rows(prices, prior)
            out = self.run_cli('replay', prices, '--symbol', 'BTCUSD')
            self.assertEqual(out.returncode, 0, out.stderr)
            report = json.loads(out.stdout)
            self.assertEqual(report['data_quality']['invalid_bars_in_input'], 1)
            self.assertEqual(report['decision']['reason'], 'next_open_unavailable')
            self.assertEqual(report['trades'], [])


class BTCDemoTests(unittest.TestCase):
    run_cli = test_cli.CLITests.run_cli

    def test_demo_exports_two_weekend_directions_and_a_replayable_btc_monitor(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            prices, html, decision = root / 'btc.csv', root / 'btc.html', root / 'btc.json'
            cmd = self.run_cli('demo', '--symbol', 'BTCUSD', '--csv', prices, '--html', html, '--json', decision)
            self.assertEqual(cmd.returncode, 0, cmd.stderr)
            self.assertEqual(cmd.stdout, '')
            report = json.loads(decision.read_text(encoding='utf-8'))
            self.assertEqual((report['symbol'], report['price_unit'], report['source']),
                             ('BTCUSD', 'USD per BTC', 'synthetic_demo'))
            self.assertEqual([t['signal']['side'] for t in report['trades']], ['long', 'short'])
            self.assertEqual([datetime.fromisoformat(t['entry_time'].replace('Z', '+00:00')).weekday()
                              for t in report['trades']], [5, 6])
            self.assertIsNone(report['pending'])
            self.assertIsNone(report['unresolved'])
            self.assertFalse(report['execution']['real_orders_enabled'])
            self.assertNotIn(str(root), decision.read_text(encoding='utf-8'))
            rendered = html.read_text(encoding='utf-8')
            for marker in ('<h1>BTCUSD Monitor</h1>', 'USD/BTC', 'Synthetic demo', 'Execution disabled'):
                self.assertIn(marker, rendered)
            self.assertNotIn('USD/oz', rendered)
            test_cli.assert_risk_monitor(self, report, rendered)
            with prices.open(newline='', encoding='utf-8') as fixture:
                self.assertEqual({row['symbol'] for row in csv.DictReader(fixture)}, {'BTCUSD'})
            for flags in ((), ('--stress',)):
                with self.subTest(flags=flags):
                    cmd = self.run_cli('replay', prices, '--symbol', 'BTCUSD', '--synthetic', *flags)
                    self.assertEqual(cmd.returncode, 0, cmd.stderr)
                    check = json.loads(cmd.stdout)
                    self.assertEqual(check['source'], 'synthetic_csv')
                    self.assertEqual(check['signals'], report['signals'])
                    self.assertEqual(check['ledger'], report['ledger'])
                    self.assertEqual(check['replay_model']['round_trip_price_cost'], '30' if flags else '15')
                    if flags:
                        self.assertEqual(len(check['trades']), 2)
                        for stress, baseline in zip(check['trades'], report['trades']):
                            self.assertLess(D(stress['lots']), D(baseline['lots']))
                            self.assertLess(D(stress['net_usd']), D(baseline['net_usd']))
                    else:
                        self.assertEqual(check['trades'], report['trades'])

    def test_cli_rejects_btc_case_and_suffix_aliases(self):
        for bad in ('BTCUSDm', 'btcusd', 'BTCUSD '):
            with self.subTest(symbol=bad):
                cmd = self.run_cli('demo', '--symbol', bad)
                self.assertEqual(cmd.returncode, 2)
                self.assertIn('invalid choice', cmd.stderr)
