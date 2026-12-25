import csv
from decimal import Decimal as D
from html import escape
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest


def assert_risk_monitor(test, report, rendered):
    test.assertEqual(report['schema_version'], 2)
    test.assertEqual(report['risk_policy_version'], '0.2')
    test.assertNotIn('risk_fraction', report['replay_model'])
    risk = report['risk']
    test.assertEqual(risk['scope'], 'single_symbol_replay_not_account_wide')
    test.assertEqual((risk['day_timezone'], risk['daily_loss_limit_fraction'], risk['max_trade_risk_fraction']),
                     ('UTC', '0.02', '0.01'))
    test.assertIn('Risk policy 0.2', rendered)
    test.assertIn('UTC daily loss budget', rendered)
    test.assertIn('Net planned R:R', rendered)
    for day in risk['utc_days']:
        fields = ('utc_date', 'starting_equity_usd', 'loss_limit_usd', 'loss_used_usd',
                  'open_reserved_usd', 'available_usd', 'state')
        row = '<tr>' + ''.join(f'<td>{escape(day[key])}</td>' for key in fields) + '</tr>'
        test.assertIn(row, rendered)
    test.assertEqual(len(risk['entry_decisions']), len(report['trades']))
    for trade, decision in zip(report['trades'], risk['entry_decisions']):
        test.assertEqual(trade['initial_risk_usd'], decision['proposed_risk_usd'])
        test.assertEqual(trade['net_planned_reward_risk'], decision['net_planned_reward_risk'])
        test.assertLessEqual(D(trade['initial_risk_usd']), D(trade['entry_budget_usd']))
        test.assertLessEqual(D(trade['entry_budget_usd']), D(trade['entry_equity_usd']) * D(trade['tier_fraction']))
        test.assertLessEqual(D(trade['tier_fraction']), D('0.01'))
        test.assertLessEqual(D(trade['entry_budget_usd']), D(decision['daily_remaining_usd']))
        test.assertIn(f"<td>{trade['net_planned_reward_risk']}</td>", rendered)
        test.assertIn(f"<td>{trade['initial_risk_usd']}</td>", rendered)


class CLITests(unittest.TestCase):
    def run_cli(self, *args):
        return subprocess.run([sys.executable, '-m', 'forexlab', *map(str, args)],
                              capture_output=True, encoding='utf-8',
                              env={**os.environ, 'PYTHONUTF8': '1'})

    def test_synthetic_demo_exports_a_sanitized_monitor_and_replayable_csv(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            html, prices = root / 'monitor.html', root / 'fixture.csv'
            demo = self.run_cli('demo', '--html', html, '--csv', prices, '--symbol', 'XAUUSD')
            self.assertEqual(demo.returncode, 0, demo.stderr)
            report = json.loads(demo.stdout)
            self.assertEqual(report['symbol'], 'XAUUSD')
            self.assertEqual(report['source'], 'synthetic_demo')
            self.assertEqual([s['side'] for s in report['signals']], ['long', 'short'])
            self.assertEqual(len(report['trades']), 2)
            self.assertEqual(report['execution']['real_orders_enabled'], False)
            self.assertNotIn(str(root), demo.stdout)
            rendered = html.read_text(encoding='utf-8')
            for marker in ('Synthetic demo', '2300.25', 'Execution disabled', 'first_touch_sweep_reclaim'):
                self.assertIn(marker, rendered)
            self.assertNotIn('<button', rendered)
            assert_risk_monitor(self, report, rendered)
            with prices.open(newline='', encoding='utf-8') as fixture:
                self.assertEqual({row['symbol'] for row in csv.DictReader(fixture)}, {'XAUUSD'})
            out = self.run_cli('replay', prices, '--synthetic', '--stress')
            self.assertEqual(out.returncode, 0, out.stderr)
            stressed = json.loads(out.stdout)
            self.assertEqual(stressed['signals'], report['signals'])
            self.assertEqual(stressed['replay_model']['round_trip_price_cost'], '0.80')
            self.assertLess(float(stressed['trades'][0]['net_usd']), float(report['trades'][0]['net_usd']))

    def test_rejects_non_gold_symbols_without_guessing_aliases(self):
        for symbol in ('EURUSD', 'XAUUSD.a', 'xauusd'):
            out = self.run_cli('demo', '--symbol', symbol)
            self.assertEqual(out.returncode, 2)
            self.assertIn('XAUUSD', out.stderr)

    def test_mt5_cli_requires_explicit_readonly_consent_before_any_connection(self):
        base = ('mt5-readonly', '--terminal-exe', 'missing.exe', '--demo-login', '42', '--server', 'Example')
        denied = self.run_cli(*base)
        self.assertEqual(denied.returncode, 2)
        self.assertIn('requires --confirm-read-only', denied.stderr)
        btc_denied = self.run_cli(*base, '--symbol', 'BTCUSD')
        self.assertEqual(btc_denied.returncode, 2)
        self.assertIn('requires --confirm-read-only', btc_denied.stderr)
        alias = self.run_cli(*base, '--confirm-read-only', '--symbol', 'XAUUSDm')
        self.assertEqual(alias.returncode, 2)
        self.assertIn('invalid choice', alias.stderr)

    def test_csv_refuses_duplicate_and_non_gold_rows(self):
        with TemporaryDirectory() as directory:
            prices = Path(directory) / 'fixture.csv'
            row = 'XAUUSD,2025-01-06T07:00:00Z,2300,2303,2299,2302\n'
            for body, reason in ((row + row, 'unique'), (row.replace('XAUUSD', 'XAUUSD.a'), 'exact symbol'),
                                 (row.replace('07:00:00Z', '07:03:00Z'), 'M5 grid')):
                with self.subTest(reason=reason):
                    prices.write_text('symbol,time,open,high,low,close\n' + body, encoding='utf-8')
                    rejected = self.run_cli('replay', prices)
                    self.assertEqual(rejected.returncode, 2)
                    self.assertIn(reason, rejected.stderr)
