"""All broker/terminal data in this suite is invented; never import the MT5 wheel."""

from datetime import timedelta, timezone
from decimal import Decimal as D
from io import StringIO
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from forexlab.demo_dispatch import DemoJournal, DispatchBlocked, DispatchState
from forexlab.mt5_preflight import DemoIdentity, PreflightError, PreflightPolicy
from forexlab.signal import STEP
from tests.test_mt5_preflight import BrokerDouble, DATA_DIR, INSTALL


class PilotStandIn(BrokerDouble):
    def __init__(self):
        super().__init__()
        self.account.balance = self.account.equity
        self.account.credit = 0
        self.history_deals = self.history_orders = ()
        self.simulated_requests = []
        self.before_simulation = lambda: None
        self.after_simulation = lambda: None
        self.reply = dict(retcode=10009, order=101, deal=202)

    def history_deals_get(self, *args, **kwargs):
        self.calls.append(('history_deals', args, kwargs))
        return self.history_deals

    def history_orders_get(self, *args, **kwargs):
        self.calls.append(('history_orders', args, kwargs))
        return self.history_orders

    def simulate_entry(self, request):
        self.before_simulation()
        self.simulated_requests.append(request.copy())
        common = {field: request[field] for field in ('symbol', 'type', 'magic', 'comment')}
        protection = {field: request[field] for field in ('sl', 'tp')}
        self.history_orders = (SimpleNamespace(ticket=101, position_id=303, state=4, type_filling=0,
                                               volume_initial=request['volume'], volume_current=0,
                                               **common, **protection),)
        self.history_deals = (SimpleNamespace(ticket=202, order=101, position_id=303, entry=0,
                                              volume=request['volume'], **common),)
        self.positions = (SimpleNamespace(ticket=404, identifier=303, volume=request['volume'],
                                          **common, **protection),)
        self.after_simulation()
        return SimpleNamespace(**self.reply, request=SimpleNamespace(**request))


class CleanDayBudgetTests(unittest.TestCase):
    def setUp(self):
        self.api = PilotStandIn()
        self.identity = DemoIdentity(INSTALL, DATA_DIR, 42, 'Example-Server')

    def budget(self):
        from forexlab.demo_entry import clean_utc_day_budget

        return clean_utc_day_budget(self.api, self.identity, 'USD', self.api.now)

    def test_uses_only_clean_same_account_utc_opening_equity(self):
        budget = self.budget()
        self.assertEqual((budget.login, budget.server, budget.currency, budget.utc_day,
                          budget.opening_equity, budget.remaining),
                         (42, 'Example-Server', 'USD', self.api.now.date(), D('10000'), D('200')))
        start = self.api.now.replace(hour=0, minute=0, second=0, microsecond=0)
        self.assertIs(start.tzinfo, timezone.utc)
        for method in ('history_deals', 'history_orders'):
            self.assertIn((method, (start, self.api.now), {}), self.api.calls)

    def test_missing_or_nonempty_history_is_not_a_clean_opening_anchor(self):
        for field in ('history_deals', 'history_orders'):
            for evidence in (None, (object(),), [], False):
                with self.subTest(field=field, evidence=evidence):
                    setattr(self.api, field, evidence)
                    with self.assertRaisesRegex(PreflightError, 'history'):
                        self.budget()
                    setattr(self.api, field, ())
        self.api.now += timedelta(days=1)
        self.api.history_deals = (object(),)  # A new UTC day is not a reset without broker evidence.
        with self.assertRaisesRegex(PreflightError, 'history'):
            self.budget()

    def test_account_must_be_flat_and_unchanged_from_start_to_end_of_history_reads(self):
        for field, value in (('credit', 1), ('balance', 9999), ('balance', None), ('currency', 'EUR')):
            with self.subTest(field=field, value=value):
                old = getattr(self.api.account, field)
                setattr(self.api.account, field, value)
                with self.assertRaises(PreflightError):
                    self.budget()
                setattr(self.api.account, field, old)
        self.api.positions = (object(),)
        with self.assertRaisesRegex(PreflightError, 'flatness'):
            self.budget()
        self.api.positions = ()
        original = self.api.history_orders_get

        def change_equity(*args, **kwargs):
            self.api.account.equity = self.api.account.balance = 10001
            return original(*args, **kwargs)

        self.api.history_orders_get = change_equity
        with self.assertRaisesRegex(PreflightError, 'changed'):
            self.budget()


class Terminal(StringIO):
    def isatty(self):
        return True


class PilotWorkflowTests(unittest.TestCase):
    def setUp(self):
        from forexlab.demo_entry import pinned_pilot_account

        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / 'pilot.sqlite'
        self.executable = Path(temp.name) / 'terminal64.exe'
        self.executable.touch()
        self.data_dir = Path(temp.name) / 'demo-profile'
        self.data_dir.mkdir()
        self.api = PilotStandIn()
        self.api.terminal.path, self.api.terminal.data_path = str(self.executable.parent), str(self.data_dir)
        self.account = pinned_pilot_account(self.executable, self.data_dir, 42, 'Example-Server')
        self.journal = DemoJournal.create(self.path, self.account)
        self.policy = PreflightPolicy(D('0.4'), 2, 1, D('5'), D('0.25'))
        self.elapsed = 10

    def pilot(self, symbol='XAUUSD', *, tty=True, transform=lambda line: line):
        from forexlab.demo_entry import run_offline_demo_entry

        output = Terminal()

        class Operator(Terminal):
            def readline(self, *args):
                match = re.search(r'^Type exactly: (CONFIRM [0-9a-f]{16})$', output.getvalue(), re.MULTILINE)
                return transform(match[1]) + '\n'

        with patch('sys.stdin', Operator() if tty else StringIO()), patch('sys.stdout', output):
            return run_offline_demo_entry(self.api, DemoJournal(self.path, self.account), executable=self.executable,
                                          data_dir=self.data_dir, login=42, server='Example-Server', symbol=symbol,
                                          policy=self.policy, utc_clock=lambda: self.api.now,
                                          expiry_clock=lambda: self.elapsed)

    def intent(self):
        from forexlab.demo_dispatch import IntentKey

        return IntentKey(self.api.info.name, 'OB-CRT', int((self.api.signal_close - STEP).timestamp()), 'entry')

    def test_combined_strategy_confirmation_durable_send_and_independent_readback(self):
        intent = self.intent()

        reservations = []
        self.api.before_simulation = lambda: reservations.append(DemoJournal(self.path, self.account).record(intent))
        state = self.pilot()
        reservation, = reservations
        self.assertIs(reservation.state, DispatchState.DISPATCHING)
        review = json.loads(reservation.review_context)
        self.assertEqual((D(review['opening_equity']), D(review['risk'])), (D('10000'), D('6.16')))
        self.assertIs(state, DispatchState.VERIFIED, self.journal.record(intent))
        self.assertEqual(len(self.api.simulated_requests), 1)
        request, = self.api.simulated_requests
        self.assertEqual({k: request[k] for k in ('symbol', 'type', 'volume', 'sl', 'tp', 'type_filling')},
                         dict(symbol='XAUUSD', type=0, volume=0.03, sl=2300.25, tp=2308.0, type_filling=0))
        checks = [r for name, *r in self.api.calls if name == 'check']
        self.assertEqual(checks, [[request]] * 3)
        self.assertIn(('history_orders', (), {'ticket': 101}), self.api.calls)
        self.assertIn(('history_deals', (), {'ticket': 101}), self.api.calls)
        record = self.journal.record(intent)
        self.assertEqual((record.state, record.reference, record.position_ticket, record.position_identifier),
                         (DispatchState.VERIFIED, '101/202', 404, 303))

    def test_no_callback_if_journal_is_lost_after_commit_during_final_recheck(self):
        original = self.api.order_check
        checks = []

        def drop_state(request):
            checks.append(request)
            if len(checks) == 3:  # The reservation has committed and the SQLite lock was released.
                self.assertIs(self.journal.state(self.intent()), DispatchState.DISPATCHING)
                self.path.unlink()
            return original(request)

        self.api.order_check = drop_state
        with self.assertRaisesRegex(DispatchBlocked, 'journal.*no send'):
            self.pilot()
        self.assertEqual(len(checks), 3)
        self.assertEqual(self.api.simulated_requests, [])
        self.assertFalse(self.path.exists())

    def test_kill_after_commit_during_final_recheck_prevents_callback(self):
        original = self.api.order_check
        checks = []

        def intervene(request):
            checks.append(request)
            if len(checks) == 3:
                self.journal.kill()
            return original(request)

        self.api.order_check = intervene
        with self.assertRaisesRegex(DispatchBlocked, 'kill'):
            self.pilot()
        self.assertEqual(self.api.simulated_requests, [])
        self.assertIs(self.journal.state(self.intent()), DispatchState.HALTED)

    def test_missing_journal_before_review_blocks_without_reading_broker(self):
        self.path.unlink()
        with self.assertRaisesRegex(DispatchBlocked, 'journal'):
            self.pilot()
        self.assertEqual(self.api.calls, [])
        self.assertFalse(self.path.exists())

    def test_missing_history_blocks_combined_workflow_with_no_attempt(self):
        self.api.history_orders = None
        with self.assertRaisesRegex(DispatchBlocked, 'history_orders_get'):
            self.pilot()
        self.assertIsNone(self.journal.record(self.intent()))
        self.assertEqual(self.api.simulated_requests, [])

    def test_aliases_even_if_approved_read_only_are_not_order_instruments(self):
        for alias in ('GOLD.i#', 'BTCUSD#'):
            with self.subTest(alias=alias), self.assertRaisesRegex(DispatchBlocked, 'intent'):
                self.pilot(alias)
        self.api.info.name = 'GOLD.i#'
        with self.assertRaisesRegex(DispatchBlocked, 'exact broker symbol'):
            self.pilot('XAUUSD')
        self.assertEqual(self.api.simulated_requests, [])

    def test_no_real_api_method_or_noninteractive_confirmation(self):
        with self.assertRaisesRegex(DispatchBlocked, 'interactive'):
            self.pilot(tty=False)
        self.assertEqual(self.api.calls, [])
        self.api.simulate_entry = None
        self.api.order_send = lambda _: self.fail('real API method called')
        with self.assertRaisesRegex(DispatchBlocked, 'injected stand-in'):
            self.pilot()
        self.assertEqual(self.api.calls, [])

    def test_exact_confirmation_and_30_second_deadline(self):
        with self.assertRaisesRegex(DispatchBlocked, 'confirmation'):
            self.pilot(transform=lambda line: line + ' ')

        def late(line):
            self.elapsed += 30
            return line

        with self.assertRaisesRegex(DispatchBlocked, 'expired'):
            self.pilot(transform=late)
        self.assertEqual(self.api.simulated_requests, [])
        self.assertIsNone(self.journal.record(self.intent()))

    def test_moved_unpriced_quote_invalidates_exact_review(self):
        def shift(line):
            self.api.tick.bid, self.api.tick.ask = 2302.35, 2302.55
            return line

        with self.assertRaisesRegex(DispatchBlocked, 'reviewed context changed'):
            self.pilot(transform=shift)
        requests = [args[0] for name, *args in self.api.calls if name == 'check']
        self.assertEqual(len(requests), 2)
        self.assertEqual(requests[0], requests[1])  # Unpriced request; only reviewed context moved.
        self.assertEqual(self.api.simulated_requests, [])

    def test_quote_must_still_be_fresh_at_final_callback_boundary(self):
        tick = self.api.symbol_info_tick
        snapshots = []

        def stale(symbol):
            snapshots.append(symbol)
            if len(snapshots) == 7:
                self.api.now += timedelta(seconds=6)
            return tick(symbol)

        self.api.symbol_info_tick = stale
        with self.assertRaisesRegex(DispatchBlocked, 'tick is stale'):
            self.pilot()
        self.assertEqual(len(snapshots), 7)
        self.assertEqual(self.api.simulated_requests, [])
        self.assertIs(self.journal.state(self.intent()), DispatchState.HALTED)

    def test_late_history_activity_invalidates_clean_day_after_reservation(self):
        tick = self.api.symbol_info_tick
        snapshots = []

        def activity(symbol):
            snapshots.append(symbol)
            if len(snapshots) == 7:
                self.api.history_deals = (SimpleNamespace(symbol='unrelated', ticket=808),)
            return tick(symbol)

        self.api.symbol_info_tick = activity
        with self.assertRaisesRegex(DispatchBlocked, 'history_deals_get'):
            self.pilot()
        self.assertEqual(self.api.simulated_requests, [])
        self.assertIs(self.journal.state(self.intent()), DispatchState.HALTED)

    def test_final_boundary_denies_mode_identity_or_permission_change(self):
        snapshots = []
        tick = self.api.symbol_info_tick
        cases = ((self.api.account, 'trade_mode', 1, 'not demo'),  # Contest
                 (self.api.account, 'trade_mode', 2, 'not demo'),  # Real
                 (self.api.account, 'login', 99, 'account identity'),
                 (self.api.account, 'server', 'Imposter-Demo', 'account identity'),
                 (self.api.account, 'trade_expert', False, 'programmatic trading'),
                 (self.api.terminal, 'data_path', str(self.executable.parent), 'terminal identity'),
                 (self.api.terminal, 'path', str(self.data_dir), 'terminal identity'),
                 (self.api.terminal, 'tradeapi_disabled', True, 'external trading'))
        for index, (obj, field, value, reason) in enumerate(cases):
            with self.subTest(field=field, value=value):
                self.path = self.path.with_name(f'identity-{index}.sqlite')
                self.journal = DemoJournal.create(self.path, self.account)
                previous = getattr(obj, field)
                snapshots.clear()

                def change_after_journal_recheck(symbol):
                    snapshots.append(symbol)
                    if len(snapshots) == 7:
                        setattr(obj, field, value)
                    return tick(symbol)

                self.api.symbol_info_tick = change_after_journal_recheck
                with self.assertRaisesRegex(DispatchBlocked, reason):
                    self.pilot()
                setattr(obj, field, previous)
                self.assertEqual(len(snapshots), 7)
                self.assertIs(self.journal.state(self.intent()), DispatchState.HALTED)
        self.assertEqual(self.api.simulated_requests, [])

    def test_verified_first_entry_blocks_duplicate_and_mixed_symbol_after_restart(self):
        self.assertIs(self.pilot(), DispatchState.VERIFIED)
        # Even if all mutable broker evidence is empty again, the journal never replenishes.
        self.api.history_orders = self.api.history_deals = self.api.positions = ()
        with self.assertRaisesRegex(DispatchBlocked, 'duplicate'):
            self.pilot()
        self.api.use_scenario('BTCUSD', 0)
        with self.assertRaisesRegex(DispatchBlocked, 'total attempt'):
            self.pilot('BTCUSD')
        self.assertEqual(len(self.api.simulated_requests), 1)

    def test_partial_rejected_unknown_and_missing_references_latch_despite_evidence(self):
        for index, (overrides, reason) in enumerate((({'retcode': 10010}, 'send_partial'),
                                                    ({'retcode': 10006}, 'send_rejected'),
                                                    ({'retcode': 777777}, 'send_unknown'),
                                                    ({'deal': '202'}, 'send_reference_missing'))):
            with self.subTest(overrides=overrides):
                self.path = self.path.with_name(f'status-{index}.sqlite')
                self.journal = DemoJournal.create(self.path, self.account)
                self.api.history_orders = self.api.history_deals = self.api.positions = ()
                self.api.reply = dict(retcode=10009, order=101, deal=202) | overrides
                self.assertIs(self.pilot(), DispatchState.HALTED)
                self.assertEqual(self.journal.record(self.intent()).detail, reason)
                self.assertIsNone(self.journal.record(self.intent()).position_ticket)
        self.api.use_scenario('BTCUSD', 0)
        with self.assertRaisesRegex(DispatchBlocked, 'unresolved'):
            self.pilot('BTCUSD')
        self.assertEqual(len(self.api.simulated_requests), 4)

    def test_done_echo_with_unchanged_account_state_is_not_a_verified_entry(self):
        def no_broker_effect():
            self.api.history_orders = self.api.history_deals = self.api.positions = ()

        self.api.after_simulation = no_broker_effect
        self.assertIs(self.pilot(), DispatchState.HALTED)
        record = self.journal.record(self.intent())
        self.assertEqual((record.detail, record.reference, record.position_ticket), ('readback_missing', '101/202', None))
        self.assertEqual(len(self.api.simulated_requests), 1)

    def test_done_requires_matching_independent_history_and_position_ownership(self):
        cases = (('history_orders', 'ticket', 102), ('history_orders', 'volume_initial', 0.01),
                 ('history_orders', 'type_filling', 1), ('history_deals', 'position_id', 999),
                 ('history_deals', 'symbol', 'BTCUSD'), ('history_deals', 'volume', 0.01),
                 ('history_deals', 'type', 1), ('positions', 'identifier', 999), ('positions', 'ticket', '404'),
                 ('positions', 'sl', 0), ('positions', 'tp', 0), ('positions', 'magic', 0),
                 ('positions', 'comment', 'another strategy'))
        for index, (group, field, wrong) in enumerate(cases):
            with self.subTest(group=group, field=field):
                self.path = self.path.with_name(f'proof-{index}.sqlite')
                self.journal = DemoJournal.create(self.path, self.account)
                self.api.history_orders = self.api.history_deals = self.api.positions = ()
                self.api.after_simulation = lambda: setattr(getattr(self.api, group)[0], field, wrong)
                self.assertIs(self.pilot(), DispatchState.HALTED)
                self.assertEqual(self.journal.record(self.intent()).detail, 'readback_conflict')

    def test_account_switch_during_independent_reads_cannot_certify_done(self):
        original = self.api.history_orders_get

        def switch(*args, **kwargs):
            if kwargs:
                self.api.account.login = 43
            return original(*args, **kwargs)

        self.api.history_orders_get = switch
        self.assertIs(self.pilot(), DispatchState.HALTED)
        self.assertEqual(self.journal.record(self.intent()).detail, 'readback_conflict')
