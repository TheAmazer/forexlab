from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from decimal import Decimal
import multiprocessing
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Event
import unittest

from forexlab.demo_dispatch import (
    AccountIdentity, CheckedOrder, DemoDispatcher, DemoJournal, DispatchBlocked, DispatchState,
    IntentKey, Readback, ReadbackStatus, SendReceipt, SendStatus,
)


ACCOUNT = AccountIdentity('isolated-demo-installation', 123, 'Example', 'demo')
INTENT = IntentKey('XAUUSD', 'OB-CRT', 1798185600, 'entry')
REQUEST = {'symbol': 'XAUUSD', 'volume': 0.01, 'side': 'buy', 'stop': 2600.0, 'target': 2605.0}
NEXT_INTENT = replace(INTENT, signal_bar=INTENT.signal_bar + 300)


class SimulatedPort:
    def __init__(self):
        self.calls = []
        self.account = ACCOUNT
        self.request = REQUEST.copy()
        self.receipt = SendReceipt(SendStatus.DONE, 'example-order')
        self.evidence = Readback(ReadbackStatus.VERIFIED, ACCOUNT, 'example-order')
        self.on_send = lambda: None
        self.on_readback = lambda: None

    def preflight(self, intent):
        self.calls.append(('preflight', intent))
        return CheckedOrder(self.account, self.request)

    def send(self, order):
        self.calls.append(('send', order.request))
        self.on_send()
        return self.receipt

    def read_back(self, order, receipt):
        self.calls.append(('read_back', receipt))
        self.on_readback()
        return self.evidence


def _crash_during_send(path):
    port = SimulatedPort()
    port.on_send = lambda: os._exit(81)
    dispatcher = DemoDispatcher(DemoJournal(path, ACCOUNT), port)
    dispatcher.dispatch(dispatcher.approve(dispatcher.prepare(INTENT)))


class DemoDispatchTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / 'demo.sqlite'
        self.journal = DemoJournal.create(self.path, ACCOUNT)
        self.port = SimulatedPort()
        self.now = 10
        self.dispatcher = self.new_dispatcher()

    def new_dispatcher(self):
        return DemoDispatcher(DemoJournal(self.path, ACCOUNT), self.port, clock=lambda: self.now)

    def approval(self, dispatcher=None, intent=INTENT):
        dispatcher = dispatcher or self.dispatcher
        return dispatcher.approve(dispatcher.prepare(intent))

    def sent(self):
        return [request for call, request in self.port.calls if call == 'send']

    def test_verified_readback_completes_a_durably_committed_dispatch(self):
        def check_committed():
            reopened = DemoJournal(self.path, ACCOUNT)
            self.assertEqual(reopened.state(INTENT), DispatchState.DISPATCHING)
            self.assertEqual(reopened.request(INTENT), REQUEST)

        self.port.on_send = check_committed
        self.port.on_readback = check_committed
        self.assertEqual(self.dispatcher.dispatch(self.approval()), DispatchState.VERIFIED)
        self.assertEqual(self.port.calls, [
            ('preflight', INTENT), ('preflight', INTENT), ('send', REQUEST),
            ('read_back', self.port.receipt),
        ])
        self.assertEqual(self.journal.state(INTENT), DispatchState.VERIFIED)

    def test_approval_expires_even_if_it_was_not_clicked_until_just_before_expiry(self):
        order = self.dispatcher.prepare(INTENT)
        self.now = order.expires_at - 1
        approval = self.dispatcher.approve(order)
        self.now = order.expires_at
        with self.assertRaisesRegex(DispatchBlocked, 'expired'):
            self.dispatcher.dispatch(approval)
        self.assertEqual(self.sent(), [])
        self.assertIsNone(self.journal.state(INTENT))

    def test_approval_expiring_during_final_preflight_blocks_send(self):
        approval = self.approval()
        original = self.port.preflight

        def slow_preflight(intent):
            self.now = approval.order.expires_at
            return original(intent)

        self.port.preflight = slow_preflight
        with self.assertRaisesRegex(DispatchBlocked, 'expired'):
            self.dispatcher.dispatch(approval)
        self.assertEqual(self.sent(), [])

    def test_exact_binding_rejects_numeric_type_change_and_consumes_approval(self):
        approval = self.approval()
        self.port.request['stop'] = 2600  # numerically equal, but not the exact reviewed primitive
        with self.assertRaisesRegex(DispatchBlocked, 'changed'):
            self.dispatcher.dispatch(approval)
        self.port.request = REQUEST.copy()
        with self.assertRaisesRegex(DispatchBlocked, 'approval'):
            self.dispatcher.dispatch(approval)
        self.assertEqual(self.sent(), [])

    def test_approval_from_previous_session_or_copied_object_is_not_authority(self):
        order = self.dispatcher.prepare(INTENT)
        with self.assertRaises(DispatchBlocked):
            self.dispatcher.approve(replace(order))
        approval = self.dispatcher.approve(order)
        for dispatcher, supplied in ((self.new_dispatcher(), approval), (self.dispatcher, replace(approval))):
            with self.assertRaises(DispatchBlocked):
                dispatcher.dispatch(supplied)
        self.assertEqual(self.sent(), [])

    def test_seal_is_detached_and_field_order_is_not_a_change(self):
        order = self.dispatcher.prepare(INTENT)
        order.request['volume'] = 200
        self.port.request = dict(reversed(tuple(REQUEST.items())))
        self.assertEqual(self.dispatcher.dispatch(self.dispatcher.approve(order)), DispatchState.VERIFIED)
        self.assertEqual(self.sent(), [REQUEST])

    def test_invalid_primitives_and_symbol_alias_are_not_reviewable(self):
        for field, value in [('stop', float('inf')), ('stop', Decimal('2600')),
                             ('stop', {'price': 2600}), ('symbol', 'XAUUSD.m'), (5, 'value')]:
            with self.subTest(field=field, value=value):
                self.port.request = {**REQUEST, field: value}
                with self.assertRaises(DispatchBlocked):
                    self.dispatcher.prepare(INTENT)
        with self.assertRaises(DispatchBlocked):
            self.dispatcher.prepare(replace(INTENT, symbol='XAUUSD.m'))
        self.assertEqual(self.sent(), [])

    def test_any_change_in_account_pin_at_submission_blocks_send(self):
        for changed in [replace(ACCOUNT, mode='live'), replace(ACCOUNT, server='Example '),
                        replace(ACCOUNT, login=456), replace(ACCOUNT, terminal='other-installation')]:
            with self.subTest(changed=changed):
                self.port.account = ACCOUNT
                approval = self.approval()
                self.port.account = changed
                with self.assertRaisesRegex(DispatchBlocked, 'account'):
                    self.dispatcher.dispatch(approval)
        self.assertEqual(self.sent(), [])

    def test_verified_intent_cannot_be_dispatched_again_after_restart(self):
        self.dispatcher.dispatch(self.approval())
        reopened = self.new_dispatcher()
        self.port.request['volume'] = 0.02
        with self.assertRaisesRegex(DispatchBlocked, 'duplicate'):
            reopened.dispatch(self.approval(reopened))
        self.assertEqual(self.sent(), [REQUEST])

    def test_verified_send_exhausts_account_cap_across_symbols_dates_and_restart(self):
        self.assertEqual(self.dispatcher.dispatch(self.approval()), DispatchState.VERIFIED)
        self.port.request['symbol'] = 'BTCUSD'
        reopened = self.new_dispatcher()
        later = replace(INTENT, symbol='BTCUSD', signal_bar=INTENT.signal_bar + 86400)
        with self.assertRaisesRegex(DispatchBlocked, 'total attempt'):
            reopened.dispatch(self.approval(reopened, later))
        self.assertEqual(self.sent(), [REQUEST])
        self.assertIsNone(self.journal.state(later))

    def test_corrupt_or_inconsistent_journal_does_not_allow_a_send(self):
        self.assertEqual(self.dispatcher.dispatch(self.approval()), DispatchState.VERIFIED)
        with closing(sqlite3.connect(self.path, isolation_level=None)) as db:
            db.execute('DELETE FROM dispatch')  # Row loss must not clear the account-wide cap.
        for corrupt in (False, True):
            with self.subTest(corrupt=corrupt):
                if corrupt:
                    self.path.write_bytes(b'not sqlite')
                dispatcher = self.new_dispatcher()
                with self.assertRaisesRegex(DispatchBlocked, 'journal'):
                    dispatcher.dispatch(self.approval(dispatcher, NEXT_INTENT))
        self.assertEqual(self.sent(), [REQUEST])

    def test_process_death_in_send_leaves_a_restart_safe_account_hold(self):
        child = multiprocessing.get_context('spawn').Process(target=_crash_during_send, args=(self.path,))
        child.start()
        try:
            child.join(10)
            self.assertEqual(child.exitcode, 81)
        finally:
            if child.is_alive():
                child.kill()
                child.join()
            child.close()

        self.assertEqual(self.journal.state(INTENT), DispatchState.DISPATCHING)
        reopened = self.new_dispatcher()
        with self.assertRaisesRegex(DispatchBlocked, 'unresolved'):
            reopened.dispatch(self.approval(reopened, NEXT_INTENT))
        self.assertEqual(self.sent(), [])

    def test_concurrent_dispatch_cannot_replay_or_submit_another_intent_in_flight(self):
        entered, release = Event(), Event()

        def wait_in_send():
            entered.set()
            if not release.wait(10):
                raise RuntimeError('test did not release the simulated callback')

        self.port.on_send = wait_in_send
        with ThreadPoolExecutor() as pool:
            first = pool.submit(self.dispatcher.dispatch, self.approval())
            try:
                self.assertTrue(entered.wait(5))
                reopened = self.new_dispatcher()
                for intent, error in ((INTENT, 'duplicate'), (NEXT_INTENT, 'unresolved')):
                    with self.assertRaisesRegex(DispatchBlocked, error):
                        reopened.dispatch(self.approval(reopened, intent))
                self.assertEqual(self.sent(), [REQUEST])
            finally:
                release.set()
            self.assertEqual(first.result(5), DispatchState.VERIFIED)

    def test_sqlite_commit_failure_blocks_send_and_rolls_back_reservation(self):
        # A real rollback-journal reader lets the claim write but prevents commit.
        reader = sqlite3.connect(self.path, isolation_level=None)
        try:
            reader.execute('BEGIN')
            reader.execute('SELECT state FROM dispatch').fetchall()
            with self.assertRaisesRegex(DispatchBlocked, 'journal'):
                self.dispatcher.dispatch(self.approval())
        finally:
            reader.close()
        self.assertEqual(self.sent(), [])
        self.assertIsNone(self.journal.state(INTENT))

    def test_missing_journal_never_recreates_state_on_dispatch(self):
        approval = self.approval()
        self.path.unlink()
        with self.assertRaisesRegex(DispatchBlocked, 'journal'):
            self.dispatcher.dispatch(approval)
        self.assertFalse(self.path.exists())
        self.assertEqual(self.sent(), [])

    def test_lost_send_response_attempts_readback_but_halts_even_if_evidence_looks_good(self):
        def response_lost():
            raise TimeoutError('simulated lost response')

        self.port.on_send = response_lost
        self.assertEqual(self.dispatcher.dispatch(self.approval()), DispatchState.HALTED)
        self.assertEqual(self.port.calls[-1], ('read_back', SendReceipt(SendStatus.UNKNOWN)))
        record = DemoJournal(self.path, ACCOUNT).record(INTENT)
        self.assertEqual((record.state, record.detail), (DispatchState.HALTED, 'send_unknown'))
        self.port.request['symbol'] = 'BTCUSD'
        reopened = self.new_dispatcher()
        with self.assertRaisesRegex(DispatchBlocked, 'unresolved'):
            reopened.dispatch(self.approval(reopened, replace(NEXT_INTENT, symbol='BTCUSD')))
        self.assertEqual(self.sent(), [REQUEST])

    def test_non_done_receipt_is_not_a_fill_even_with_positive_readback(self):
        for i, status in enumerate((SendStatus.PARTIAL, SendStatus.PLACED,
                                    SendStatus.UNKNOWN, SendStatus.REJECTED)):
            with self.subTest(status=status):
                self.path = self.path.with_name(f'{i}.sqlite')
                self.journal = DemoJournal.create(self.path, ACCOUNT)
                self.port = SimulatedPort()
                self.port.receipt = SendReceipt(status, 'example-order')
                dispatcher = self.new_dispatcher()
                self.assertEqual(dispatcher.dispatch(self.approval(dispatcher)), DispatchState.HALTED)
                self.assertEqual(self.port.calls[-1], ('read_back', self.port.receipt))
                record = self.journal.record(INTENT)
                self.assertEqual((record.state, record.detail, record.reference),
                                 (DispatchState.HALTED, f'send_{status.value.lower()}', 'example-order'))

    def test_done_without_authoritative_matching_readback_halts(self):
        mismatch_account = replace(ACCOUNT, login=456)
        for i, evidence in enumerate([
                None, Readback(ReadbackStatus.MISSING), Readback(ReadbackStatus.REJECTED),
                Readback(ReadbackStatus.VERIFIED, mismatch_account, 'example-order'),
                Readback(ReadbackStatus.VERIFIED, ACCOUNT, 'unrelated-order'),
        ]):
            with self.subTest(evidence=evidence):
                self.path = self.path.with_name(f'{i}.sqlite')
                self.journal = DemoJournal.create(self.path, ACCOUNT)
                self.port = SimulatedPort()
                self.port.evidence = evidence
                dispatcher = self.new_dispatcher()
                self.assertEqual(dispatcher.dispatch(self.approval(dispatcher)), DispatchState.HALTED)
                self.assertEqual(self.journal.state(INTENT), DispatchState.HALTED)
                self.assertEqual(self.sent(), [REQUEST])

    def test_readback_exception_halts_with_no_second_send(self):
        def read_failed():
            raise ConnectionError('simulated read-back unavailable')

        self.port.on_readback = read_failed
        self.assertEqual(self.dispatcher.dispatch(self.approval()), DispatchState.HALTED)
        self.assertEqual(self.journal.record(INTENT).detail, 'readback_failed')
        self.assertEqual(self.sent(), [REQUEST])

    def test_failed_outcome_write_leaves_dispatching_and_blocks_later_sends(self):
        from forexlab.demo_dispatch import DispatchUncertain

        def reject_outcome_write():
            with closing(sqlite3.connect(self.path, isolation_level=None)) as db:
                db.execute('''CREATE TRIGGER fail_outcome BEFORE UPDATE ON dispatch
                    BEGIN SELECT RAISE(ABORT, 'test journal failure'); END''')

        self.port.on_readback = reject_outcome_write
        with self.assertRaises(DispatchUncertain):
            self.dispatcher.dispatch(self.approval())
        self.assertEqual(self.journal.state(INTENT), DispatchState.DISPATCHING)
        reopened = self.new_dispatcher()
        with self.assertRaisesRegex(DispatchBlocked, 'unresolved'):
            reopened.dispatch(self.approval(reopened, NEXT_INTENT))
        self.assertEqual(self.sent(), [REQUEST])

    def test_manual_kill_blocks_preexisting_and_new_approvals_across_restarts(self):
        approval = self.approval()
        self.journal.kill()
        with self.assertRaisesRegex(DispatchBlocked, 'kill'):
            self.dispatcher.dispatch(approval)
        reopened = self.new_dispatcher()
        with self.assertRaisesRegex(DispatchBlocked, 'kill'):
            reopened.dispatch(self.approval(reopened, NEXT_INTENT))
        with self.assertRaises(FileExistsError):
            DemoJournal.create(self.path, ACCOUNT)
        self.assertEqual(self.sent(), [])

    def test_kill_during_send_does_not_override_readback_or_allow_another_send(self):
        self.port.on_send = self.journal.kill
        self.assertEqual(self.dispatcher.dispatch(self.approval()), DispatchState.VERIFIED)
        reopened = self.new_dispatcher()
        with self.assertRaisesRegex(DispatchBlocked, 'kill'):
            reopened.dispatch(self.approval(reopened, NEXT_INTENT))
        self.assertEqual(self.sent(), [REQUEST])

    def test_a_journal_cannot_be_reused_under_a_different_demo_pin(self):
        self.port.account = replace(ACCOUNT, terminal='unrelated-demo-installation')
        dispatcher = DemoDispatcher(DemoJournal(self.path, self.port.account), self.port)
        with self.assertRaisesRegex(DispatchBlocked, 'journal.*account pin'):
            dispatcher.dispatch(self.approval(dispatcher))
        self.assertEqual(self.sent(), [])

    def test_unidentifiable_done_and_malformed_receipt_both_halt(self):
        for i, (receipt, reason) in enumerate(((SendReceipt(SendStatus.DONE), 'send_reference_missing'),
                                                (None, 'send_unknown'))):
            with self.subTest(receipt=receipt):
                self.path = self.path.with_name(f'{i}.sqlite')
                self.journal = DemoJournal.create(self.path, ACCOUNT)
                self.port = SimulatedPort()
                self.port.receipt = receipt
                dispatcher = self.new_dispatcher()
                self.assertEqual(dispatcher.dispatch(self.approval(dispatcher)), DispatchState.HALTED)
                self.assertEqual(self.journal.record(INTENT).detail, reason)
