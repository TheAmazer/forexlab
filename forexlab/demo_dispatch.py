"""Supervised dispatch, exact approval and durable admission; no broker dependency."""

from contextlib import closing, contextmanager
from dataclasses import dataclass
from enum import Enum
import json
from pathlib import Path
import re
import sqlite3
from threading import Lock
from time import monotonic
from typing import Protocol

from .instruments import PROFILES


APPROVAL_SECONDS = 30
_JOURNAL_VERSION = 2  # No migration/reprovisioning of an existing pilot journal.


def _exact_label(value):
    return type(value) is str and bool(value) and value.strip() == value and value.isprintable()


class DispatchBlocked(ValueError):
    """No send callback was made for this call."""


class DispatchUncertain(RuntimeError):
    """A callback may have sent; durable completion could not be confirmed."""


class DispatchState(Enum):
    DISPATCHING = 'DISPATCHING'
    VERIFIED = 'VERIFIED'
    HALTED = 'HALTED'


class SendStatus(Enum):
    DONE = 'DONE'
    PARTIAL = 'PARTIAL'
    PLACED = 'PLACED'
    UNKNOWN = 'UNKNOWN'
    REJECTED = 'REJECTED'


class ReadbackStatus(Enum):
    VERIFIED = 'VERIFIED'
    VERIFIED_PARTIAL = 'VERIFIED_PARTIAL'
    MISSING = 'MISSING'
    REJECTED = 'REJECTED'
    CONFLICT = 'CONFLICT'


Primitive = str | int | float | bool | None


@dataclass(frozen=True)
class AccountIdentity:
    terminal: str  # Exact resolved installation identity supplied by the port.
    login: int
    server: str
    mode: str

    def _is_demo(self):
        return (_exact_label(self.terminal) and _exact_label(self.server)
                and type(self.login) is int and self.login > 0
                and type(self.mode) is str and self.mode == 'demo')


@dataclass(frozen=True)
class IntentKey:
    symbol: str
    strategy_family: str
    signal_bar: int  # UTC epoch seconds, M5 candle open
    action: str

    def _key(self):
        return json.dumps((self.symbol, self.strategy_family, self.signal_bar, self.action))


@dataclass(frozen=True)
class CheckedOrder:
    account: AccountIdentity
    request: dict[str, Primitive]
    review_context: str | None = None  # Canonical local evidence, never part of the broker request.


@dataclass(frozen=True)
class SealedOrder:
    account: AccountIdentity
    intent: IntentKey
    canonical_request: str
    expires_at: float
    review_context: str | None = None

    @property
    def request(self) -> dict[str, Primitive]:
        """Return a detached copy; editing it never changes the reviewed request."""
        return json.loads(self.canonical_request)


@dataclass(frozen=True)
class Approval:
    order: SealedOrder


@dataclass(frozen=True)
class SendReceipt:
    status: SendStatus
    reference: str | None = None


@dataclass(frozen=True)
class Readback:
    status: ReadbackStatus
    account: AccountIdentity | None = None
    reference: str | None = None
    position_ticket: int | None = None
    position_identifier: int | None = None
    filled_volume: str | None = None  # Audited by the broker port; canonical decimal text for IOC partials.


@dataclass(frozen=True)
class DispatchRecord:
    state: DispatchState
    canonical_request: str
    detail: str | None
    reference: str | None
    review_context: str | None
    position_ticket: int | None
    position_identifier: int | None


class SimulatedBroker(Protocol):
    """Trusted port; this module supplies no broker implementation.

    Preflight is bounded, read-only and reruns every prerequisite; it must not
    write to this journal. It returns only the exact order fields, no credentials.
    VERIFIED read-back asserts that independent orders, positions and history
    evidence matches the receipt and the intended effect (ownership, volume and
    protection, or the owned close target). It is not an echo of the send return.
    """

    def preflight(self, intent: IntentKey) -> CheckedOrder: ...
    def send(self, order: SealedOrder) -> SendReceipt: ...
    def read_back(self, order: SealedOrder, receipt: SendReceipt) -> Readback: ...


class DemoJournal:
    """One local file per pinned demo account, shared by all its symbols.

    Do not replace or recreate a used journal. This foundation cannot clear a
    kill, remove a reservation or reconcile unresolved broker state.
    """

    def __init__(self, path: Path, account: AccountIdentity, *, purpose: str | None = None):
        if type(account) is not AccountIdentity or not account._is_demo():
            raise DispatchBlocked('a resolved demo account pin is required')
        if purpose is not None and not _exact_label(purpose):
            raise DispatchBlocked('invalid journal purpose pin')
        self._uri = path.resolve().as_uri() + '?mode=rw'
        self._account = account
        identity = (account.terminal, account.login, account.server, account.mode)
        self._pin = json.dumps(identity if purpose is None else (*identity, purpose))

    @property
    def account(self) -> AccountIdentity:
        return self._account

    @classmethod
    def create(cls, path: Path, account: AccountIdentity, *, purpose: str | None = None):
        """Explicitly provision a new journal; never overwrite existing state."""
        journal = cls(path, account, purpose=purpose)
        with path.open('xb'):
            pass
        with journal._transaction(check_pin=False) as db:
            db.execute('''CREATE TABLE pin (
                identity TEXT PRIMARY KEY NOT NULL,
                killed INTEGER NOT NULL CHECK(killed IN (0, 1)),
                attempted INTEGER NOT NULL CHECK(attempted IN (0, 1))
            )''')
            db.execute('INSERT INTO pin VALUES (?, 0, 0)', (journal._pin,))
            db.execute('''CREATE TABLE dispatch (
                intent TEXT PRIMARY KEY NOT NULL, request TEXT NOT NULL,
                state TEXT NOT NULL CHECK(state IN ('DISPATCHING', 'VERIFIED', 'HALTED')),
                detail TEXT, reference TEXT, review_context TEXT, position_ticket INTEGER, position_identifier INTEGER
            )''')
            db.execute(f'PRAGMA user_version={_JOURNAL_VERSION}')
        return journal

    @contextmanager
    def _transaction(self, *, check_pin=True):
        with closing(sqlite3.connect(self._uri, uri=True, timeout=1, isolation_level=None)) as db:
            db.execute('PRAGMA synchronous=EXTRA')
            db.execute('BEGIN IMMEDIATE')
            if check_pin:
                if (db.execute('PRAGMA journal_mode').fetchone() != ('delete',)
                        or db.execute('PRAGMA user_version').fetchone() != (_JOURNAL_VERSION,)
                        or db.execute('PRAGMA integrity_check').fetchall() != [('ok',)]):
                    raise DispatchBlocked('journal format or integrity is not verified')
                pins = db.execute('SELECT identity, killed, attempted FROM pin').fetchall()
                if len(pins) != 1 or pins[0][0] != self._pin:
                    raise DispatchBlocked('journal does not match the account pin')
                _, killed, attempted = pins[0]
                if (killed not in (0, 1) or attempted not in (0, 1)
                        or db.execute('SELECT COUNT(*) FROM dispatch').fetchone() != (attempted,)):
                    raise DispatchBlocked('journal attempt state is inconsistent')
            yield db
            db.commit()

    def record(self, intent: IntentKey) -> DispatchRecord | None:
        with self._transaction() as db:
            row = db.execute('''SELECT state, request, detail, reference, review_context,
                                      position_ticket, position_identifier FROM dispatch WHERE intent = ?''',
                             (intent._key(),)).fetchone()
        return DispatchRecord(DispatchState(row[0]), *row[1:]) if row else None

    def state(self, intent: IntentKey) -> DispatchState | None:
        record = self.record(intent)
        return record.state if record else None

    def request(self, intent: IntentKey) -> dict[str, Primitive] | None:
        record = self.record(intent)
        return json.loads(record.canonical_request) if record else None

    def kill(self) -> None:
        """Durably block new reservations. It cannot undo an admitted attempt."""
        with self._transaction() as db:
            db.execute('UPDATE pin SET killed = 1')

    def require_available(self, intent: IntentKey) -> None:
        """Refuse to start review on a missing, invalid or spent account journal."""
        try:
            with self._transaction() as db:
                self._require_available(db, intent._key())
        except sqlite3.Error:
            raise DispatchBlocked('journal unavailable; no send') from None

    @staticmethod
    def _require_available(db, key):
        if db.execute('SELECT killed FROM pin').fetchall() != [(0,)]:
            raise DispatchBlocked('journal kill latch is set or invalid')
        if db.execute('SELECT 1 FROM dispatch WHERE intent = ?', (key,)).fetchone():
            raise DispatchBlocked('duplicate intent; never dispatch an intent twice')
        if db.execute('SELECT 1 FROM dispatch WHERE state != ? LIMIT 1',
                      (DispatchState.VERIFIED.value,)).fetchone():
            raise DispatchBlocked('unresolved dispatch; account halted')
        if db.execute('SELECT attempted FROM pin').fetchall() != [(0,)]:
            raise DispatchBlocked('journal total attempt cap exhausted')

    def _claim(self, order, recheck):
        with self._transaction() as db:
            key = order.intent._key()
            self._require_available(db, key)
            # Serialize the final preflight with admission; no other attempt can
            # complete between this check and the durable reservation.
            recheck()
            db.execute('INSERT INTO dispatch (intent, request, state, review_context) VALUES (?, ?, ?, ?)',
                       (key, order.canonical_request, DispatchState.DISPATCHING.value, order.review_context))
            if db.execute('UPDATE pin SET attempted = 1 WHERE attempted = 0').rowcount != 1:
                raise DispatchBlocked('journal attempt could not be reserved')

    def _verify_claim(self, order):
        try:
            with self._transaction() as db:
                if db.execute('SELECT killed, attempted FROM pin').fetchall() != [(0, 1)]:
                    raise DispatchBlocked('journal kill latch or attempt state prevents send')
                row = db.execute('''SELECT state, request, review_context, detail, reference, position_ticket,
                                           position_identifier FROM dispatch WHERE intent = ?''',
                                 (order.intent._key(),)).fetchone()
                if row != (DispatchState.DISPATCHING.value, order.canonical_request, order.review_context,
                           None, None, None, None):
                    raise DispatchBlocked('journal reservation changed; no send')
        except sqlite3.Error:
            raise DispatchBlocked('journal reservation unavailable; no send') from None

    def _finish(self, intent, state, detail, reference, evidence):
        with self._transaction() as db:
            updated = db.execute('''UPDATE dispatch SET state = ?, detail = ?, reference = ?,
                                                        position_ticket = ?, position_identifier = ?
                                    WHERE intent = ? AND state = ?''',
                                 (state.value, detail, reference, evidence.position_ticket if evidence else None,
                                  evidence.position_identifier if evidence else None, intent._key(),
                                  DispatchState.DISPATCHING.value))
            if updated.rowcount != 1:
                raise DispatchUncertain('journal reservation disappeared or changed; do not retry')


class DemoDispatcher:
    """Starts disarmed. Only locally issued approval objects are accepted."""

    def __init__(self, journal: DemoJournal, broker: SimulatedBroker, *, clock=monotonic,
                 final_guard=None, request_symbol=None):
        self._journal = journal
        self._broker = broker
        self._clock = clock
        self._final_guard = final_guard
        self._request_symbol = request_symbol
        self._lock = Lock()
        self._seal = None
        self._approval = None

    def _check(self, intent):
        if (type(intent) is not IntentKey or type(intent.symbol) is not str or intent.symbol not in PROFILES
                or not _exact_label(intent.strategy_family) or type(intent.action) is not str
                or intent.action not in ('entry', 'close') or type(intent.signal_bar) is not int
                or intent.signal_bar <= 0 or intent.signal_bar % 300):
            raise DispatchBlocked('invalid exact intent key')
        try:
            checked = self._broker.preflight(intent)
        except DispatchBlocked:
            raise
        except Exception:
            raise DispatchBlocked('broker preflight failed') from None
        if (type(checked) is not CheckedOrder or type(checked.account) is not AccountIdentity
                or not checked.account._is_demo() or checked.account != self._journal.account):
            raise DispatchBlocked('preflight account does not match the demo pin')
        if type(checked.request) is not dict:
            raise DispatchBlocked('invalid primitive order request')
        request = checked.request.copy()
        exact_symbol = intent.symbol if self._request_symbol is None else self._request_symbol
        if (any(type(key) is not str or type(value) not in (str, int, float, bool, type(None))
                for key, value in request.items()) or request.get('symbol') != exact_symbol):
            raise DispatchBlocked('invalid primitive order request')
        try:
            canonical = json.dumps(request, sort_keys=True, separators=(',', ':'),
                                   ensure_ascii=False, allow_nan=False)
            canonical.encode('utf-8')  # Reject invalid Unicode rather than coalescing surrogate pairs.
        except ValueError:
            raise DispatchBlocked('invalid primitive order request') from None
        if checked.review_context is not None and not _exact_label(checked.review_context):
            raise DispatchBlocked('invalid reviewed context')
        return canonical, checked.review_context

    def _require_fresh(self, order):
        if not self._clock() < order.expires_at:
            raise DispatchBlocked('review or approval expired')

    def prepare(self, intent: IntentKey) -> SealedOrder:
        canonical, context = self._check(intent)
        order = SealedOrder(self._journal.account, intent, canonical, self._clock() + APPROVAL_SECONDS, context)
        with self._lock:
            self._seal, self._approval = order, None
        return order

    def approve(self, order: SealedOrder) -> Approval:
        """Operator action: approve this session's exact prepared order once."""
        with self._lock:
            if self._seal is not order:
                raise DispatchBlocked('order was not prepared in this session')
            self._seal = None
            self._require_fresh(order)
            self._approval = Approval(order)
            return self._approval

    def dispatch(self, approval: Approval) -> DispatchState:
        with self._lock:
            if self._approval is not approval:
                raise DispatchBlocked('no matching unused session approval')
            self._approval = None
        order = approval.order

        def recheck():
            self._require_fresh(order)
            if self._check(order.intent) != (order.canonical_request, order.review_context):
                raise DispatchBlocked('preflight request or reviewed context changed')
            self._require_fresh(order)

        try:
            self._journal._claim(order, recheck)
        except sqlite3.Error:
            raise DispatchBlocked('journal reservation failed; no send') from None
        try:
            if self._final_guard is not None:
                recheck()
                self._journal._verify_claim(order)
                self._final_guard(order)
            self._require_fresh(order)
        except DispatchBlocked as error:
            # The slot is irrevocably consumed even when this last check prevents the callback.
            try:
                self._finish_or_uncertain(order, DispatchState.HALTED, 'final_pre_send_blocked', None, None)
            except DispatchUncertain:
                raise DispatchBlocked(f'{error}; journal could not record the block; no send; do not retry') from None
            raise
        receipt = self._send_once(order)
        detail, evidence = self._read_back(order, receipt)
        state = DispatchState.VERIFIED if detail is None else DispatchState.HALTED
        self._finish_or_uncertain(order, state, detail, receipt.reference, evidence)
        return state

    def _finish_or_uncertain(self, order, state, detail, reference, evidence):
        try:
            self._journal._finish(order.intent, state, detail, reference, evidence)
        except (sqlite3.Error, DispatchBlocked):
            raise DispatchUncertain('outcome could not be recorded in the journal; do not retry') from None

    def _send_once(self, order):
        try:
            receipt = self._broker.send(order)
        except Exception:
            return SendReceipt(SendStatus.UNKNOWN)
        if (type(receipt) is not SendReceipt or type(receipt.status) is not SendStatus
                or (receipt.reference is not None and not _exact_label(receipt.reference))):
            return SendReceipt(SendStatus.UNKNOWN)
        return receipt

    def _read_back(self, order, receipt):
        try:
            evidence = self._broker.read_back(order, receipt)
        except Exception:
            evidence = None
        # Only the separately pinned alias route may record verified IOC partial evidence.
        partial = receipt.status is SendStatus.PARTIAL and self._request_symbol is not None
        if receipt.status is not SendStatus.DONE and not partial:
            return 'send_' + receipt.status.value.lower(), None
        if not receipt.reference:
            return ('send_partial_reference_missing' if partial else 'send_reference_missing'), None
        prefix = 'send_partial_' if partial else 'readback_'
        if type(evidence) is not Readback or type(evidence.status) is not ReadbackStatus:
            return prefix + 'failed', None
        expected = ReadbackStatus.VERIFIED_PARTIAL if partial else ReadbackStatus.VERIFIED
        if evidence.status is not expected:
            return prefix + evidence.status.value.lower(), None
        if (type(evidence.account) is not AccountIdentity or not evidence.account._is_demo()
                or evidence.account != order.account or not _exact_label(evidence.reference)
                or evidence.reference != receipt.reference
                or (evidence.position_ticket is None) != (evidence.position_identifier is None)
                or any(value is not None and (type(value) is not int or not 0 < value < 2**63)
                       for value in (evidence.position_ticket, evidence.position_identifier))):
            return prefix + 'conflict', None
        if partial:
            if (evidence.position_ticket is None or type(evidence.filled_volume) is not str
                    or not re.fullmatch(r'0\.\d*[1-9]\d*', evidence.filled_volume)):
                return 'send_partial_conflict', None
            return f'send_partial_verified:volume={evidence.filled_volume}', evidence
        return None, evidence
