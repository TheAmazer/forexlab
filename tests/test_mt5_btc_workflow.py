"""Full operator pilot workflow against a synthetic binding, never the real terminal."""
from dataclasses import replace
from datetime import timedelta
from io import StringIO
from pathlib import Path
import re
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from forexlab.demo_dispatch import DispatchBlocked, DispatchState, IntentKey
from forexlab.signal import STEP
from tests.test_demo_entry import Terminal
from tests.test_mt5_btc_pilot import POLICY, SERVER, SYMBOL, XMStandIn


class XMWorkflowTests(unittest.TestCase):
    def setUp(self):
        root = TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.root = Path(root.name).resolve()
        self.exe = self.root / 'terminal64.exe'
        self.exe.touch()
        self.profile = self.root / 'profile'
        self.profile.mkdir()
        self.api = XMStandIn()
        self.api.terminal.path, self.api.terminal.data_path = str(self.root), str(self.profile)
        self.elapsed = 0

    def scope(self, **changes):
        from forexlab.mt5_btc_pilot import BtcScope
        return replace(BtcScope(self.api.now.date(), True, 120, SYMBOL, 'IOC'), **changes)

    def journal(self, *, provision=False, scope=None, login=42):
        from forexlab.mt5_btc_pilot import _fixed_journal
        return _fixed_journal(self.root, self.pin(login), scope or self.scope(), provision=provision)

    def pin(self, login=42):
        from forexlab.demo_entry import pinned_pilot_account
        return pinned_pilot_account(self.exe, self.profile, login, SERVER)

    def intent(self):
        return IntentKey('BTCUSD', 'OB-CRT', int((self.api.signal_close - STEP).timestamp()), 'entry')

    def pilot(self, *, check_only=False, respond=lambda challenge: challenge, tty=True, journal=None):
        from forexlab.mt5_btc_pilot import _run_attached
        output = Terminal()

        class Operator(Terminal):
            def readline(self, *args):
                match = re.search(r'^Type exactly: (CONFIRM [0-9a-f]{16})$', output.getvalue(), re.MULTILINE)
                return respond(match[1]) + '\n'

        with patch('sys.stdin', Operator() if tty else StringIO()), patch('sys.stdout', output):
            return _run_attached(self.api, self.exe, self.profile, self.pin(), self.scope(), POLICY,
                                 journal=journal, clock=lambda: self.api.now, expiry_clock=lambda: self.elapsed,
                                 check_only=check_only)

    def test_exact_order_is_durably_reserved_then_independently_verified_once(self):
        journal = self.journal(provision=True)
        observed = []
        self.api.before_simulation = lambda: observed.append(self.journal().record(self.intent()))
        record = self.pilot(journal=journal)
        reservation, = observed
        self.assertIs(reservation.state, DispatchState.DISPATCHING)
        self.assertEqual(record.canonical_request, reservation.canonical_request)
        self.assertIs(record.state, DispatchState.VERIFIED)
        self.assertEqual((record.reference, record.position_ticket, record.position_identifier), ('101/202', 404, 303))
        for method in ('history_orders', 'history_deals'):
            self.assertIn((method, (), {'ticket': 101}), self.api.calls)
        self.assertEqual(1, len(self.api.simulated_requests))
        with self.assertRaisesRegex(DispatchBlocked, 'duplicate|attempt'):
            self.pilot(journal=self.journal())
        self.assertEqual(1, len(self.api.simulated_requests))

    def test_partial_keeps_permanent_latch_even_with_verified_protection_and_volume(self):
        self.api.reply['retcode'] = 10010
        record = self.pilot(journal=self.journal(provision=True))
        self.assertIs(record.state, DispatchState.HALTED)
        self.assertEqual(record.detail, 'send_partial_verified:volume=0.004')
        self.assertEqual((record.reference, record.position_ticket, record.position_identifier), ('101/202', 404, 303))
        with self.assertRaisesRegex(DispatchBlocked, 'duplicate|attempt|halted'):
            self.pilot(journal=self.journal())
        self.assertEqual(len(self.api.simulated_requests), 1)

    def test_partial_without_independent_protection_is_not_verified(self):
        self.api.reply['retcode'] = 10010
        self.api.after_simulation = lambda: setattr(self.api.positions[0], 'sl', 0.0)
        record = self.pilot(journal=self.journal(provision=True))
        self.assertIs(record.state, DispatchState.HALTED)
        self.assertEqual(record.detail, 'send_partial_conflict')
        self.assertIsNone(record.position_ticket)
        self.assertEqual(len(self.api.simulated_requests), 1)

    def test_partial_rejects_inconsistent_broker_volume_pending_remainder_or_deal_reference(self):
        def wrong_position_volume(api):
            api.positions[0].volume = 0.005

        def pending_remainder(api):
            api.orders = (SimpleNamespace(ticket=101, volume_current=0.006),)

        def wrong_deal_ticket(api):
            api.history_deals[0].ticket = 909

        for corrupt in (wrong_position_volume, pending_remainder, wrong_deal_ticket):
            with self.subTest(corrupt=corrupt.__name__), TemporaryDirectory() as state_dir:
                self.api = XMStandIn()
                self.api.terminal.path, self.api.terminal.data_path = str(self.root), str(self.profile)
                self.api.reply['retcode'] = 10010
                original_send = self.api.order_send

                def send(request):
                    result = original_send(request)
                    corrupt(self.api)
                    return result

                self.api.order_send = send
                from forexlab.mt5_btc_pilot import _fixed_journal
                journal = _fixed_journal(Path(state_dir).resolve(), self.pin(), self.scope(), provision=True)
                record = self.pilot(journal=journal)
                self.assertIs(record.state, DispatchState.HALTED)
                self.assertEqual(record.detail, 'send_partial_conflict')
                self.assertIsNone(record.position_ticket)

    def test_unknown_never_retries_and_no_order_in_check_only(self):
        self.assertEqual(dict(self.pilot(check_only=True).request)['symbol'], SYMBOL)
        self.assertNotIn('send', [call[0] for call in self.api.calls])
        self.api.reply = None
        record = self.pilot(journal=self.journal(provision=True))
        self.assertIs(record.state, DispatchState.HALTED)
        self.assertEqual(record.detail, 'send_unknown')
        with self.assertRaises(DispatchBlocked):
            self.pilot(journal=self.journal())
        self.assertEqual(1, sum(call[0] == 'send' for call in self.api.calls))

    def test_expired_wrong_non_tty_or_drifted_approval_never_calls_send(self):
        journal = self.journal(provision=True)
        with self.assertRaisesRegex(DispatchBlocked, 'terminal'):
            self.pilot(tty=False, journal=journal)
        with self.assertRaisesRegex(DispatchBlocked, 'did not match'):
            self.pilot(respond=lambda _: 'yes', journal=journal)

        def late(challenge):
            self.elapsed += 30
            return challenge

        with self.assertRaisesRegex(DispatchBlocked, 'expired'):
            self.pilot(respond=late, journal=journal)

        def change(challenge):
            self.api.tick.bid += 1
            return challenge

        with self.assertRaisesRegex(DispatchBlocked, 'changed'):
            self.pilot(respond=change, journal=journal)
        self.assertNotIn('send', [call[0] for call in self.api.calls])
        self.assertIsNone(journal.record(self.intent()))

    def test_final_after_reservation_checks_clock_and_burns_slot(self):
        journal = self.journal(provision=True)
        real = journal._verify_claim

        def moved(order):
            real(order)
            self.api.now += timedelta(seconds=12)

        journal._verify_claim = moved
        with self.assertRaisesRegex(DispatchBlocked, 'tick|clock'):
            self.pilot(journal=journal)
        self.assertNotIn('send', [call[0] for call in self.api.calls])
        self.assertEqual(journal.record(self.intent()).detail, 'final_pre_send_blocked')

    def test_final_after_reservation_blocks_changed_protection_or_contract_size(self):
        for field, value in (('trade_freeze_level', 1_000_000), ('trade_contract_size', 500)):
            with self.subTest(field=field), TemporaryDirectory() as state_dir:
                self.api = XMStandIn()
                self.api.terminal.path, self.api.terminal.data_path = str(self.root), str(self.profile)
                from forexlab.mt5_btc_pilot import _fixed_journal
                journal = _fixed_journal(Path(state_dir).resolve(), self.pin(), self.scope(), provision=True)
                real = journal._verify_claim

                def changed(order):
                    real(order)
                    setattr(self.api.info, field, value)

                journal._verify_claim = changed
                with self.assertRaisesRegex(DispatchBlocked, 'contract|protection'):
                    self.pilot(journal=journal)
                self.assertNotIn('send', [call[0] for call in self.api.calls])
                self.assertEqual(journal.record(self.intent()).detail, 'final_pre_send_blocked')

    def test_final_after_reservation_blocks_account_switch_and_unrelated_exposure(self):
        for field, value in (('trade_mode', 2), ('trade_mode', 1), ('login', 44), ('orders', (object(),))):
            with self.subTest(field=field, value=value), TemporaryDirectory() as state_dir:
                self.api = XMStandIn()
                self.api.terminal.path, self.api.terminal.data_path = str(self.root), str(self.profile)
                from forexlab.mt5_btc_pilot import _fixed_journal
                journal = _fixed_journal(Path(state_dir).resolve(), self.pin(), self.scope(), provision=True)
                real = journal._verify_claim

                def changed(order):
                    real(order)
                    setattr(self.api if field == 'orders' else self.api.account, field, value)

                journal._verify_claim = changed
                with self.assertRaisesRegex(DispatchBlocked, 'not demo|identity|flatness'):
                    self.pilot(journal=journal)
                self.assertNotIn('send', [call[0] for call in self.api.calls])
                self.assertEqual(journal.record(self.intent()).detail, 'final_pre_send_blocked')

    def test_fixed_storage_is_non_reprovisioning_and_pins_login_date_offset(self):
        with self.assertRaisesRegex(DispatchBlocked, 'journal'):
            self.journal()
        self.journal(provision=True)
        with self.assertRaisesRegex(DispatchBlocked, 'already|provision'):
            self.journal(provision=True)
        for opts in ({'login': 43}, {'scope': self.scope(offset_minutes=180)},
                     {'scope': self.scope(utc_day=self.api.now.date() + timedelta(days=1))}):
            with self.subTest(opts=opts), self.assertRaises(DispatchBlocked):
                self.journal(**opts).require_available(self.intent())
        path, = self.root.rglob('*.sqlite3')
        path.unlink()
        with self.assertRaisesRegex(DispatchBlocked, 'journal'):
            self.journal()
        with self.assertRaisesRegex(DispatchBlocked, 'already|provision'):
            self.journal(provision=True)

    def test_cli_offline_injections_exercise_real_argparse_attach_send_shutdown(self):
        from forexlab.__main__ import main
        fake = ['mt5-btc-demo-pilot', '--terminal-exe', str(self.exe), '--terminal-data-dir', str(self.profile),
                '--demo-login', '42', '--server', SERVER, '--broker-symbol', SYMBOL, '--fill', 'IOC',
                '--utc-date', self.api.now.date().isoformat(), '--allow-weekday-on-pinned-date',
                '--broker-utc-offset-minutes', '120', '--max-spread', '12', '--entry-slippage-ticks', '25',
                '--exit-slippage-ticks', '25', '--round-trip-fee-per-lot', '10', '--cash-reserve', '0.25']
        output = Terminal()

        class Operator(Terminal):
            def readline(self, *args):
                match = re.findall(r'^Type exactly: (CONFIRM [0-9a-f]{16})$', output.getvalue(), re.MULTILINE)
                return match[-1] + '\n'

        with (patch('sys.stdin', Operator()), patch('sys.stdout', output),
              patch.dict(sys.modules, MetaTrader5=self.api),
              patch('forexlab.mt5_btc_pilot._local_state_root', return_value=self.root),
              patch('forexlab.mt5_btc_pilot._system_utc', side_effect=lambda: self.api.now)):
            self.assertEqual(main(fake + ['--provision-journal']), 0)
            self.assertEqual(self.api.calls, [])
            self.assertEqual(main(fake + ['--check-only']), 0)
            self.assertNotIn('send', [call[0] for call in self.api.calls])
            self.assertEqual(main(fake + ['--execute-demo']), 0)
        self.assertEqual(self.api.calls[0], ('initialize', (str(self.exe),), {'timeout': 5000}))
        self.assertEqual(self.api.calls[-1], ('shutdown',))
        self.assertEqual(1, sum(call[0] == 'send' for call in self.api.calls))
        self.assertIn('VERIFIED', output.getvalue())
