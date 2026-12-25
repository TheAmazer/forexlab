"""One locally approved, one-date XM demo BTCUSD# entry; no worker or close route."""
from dataclasses import asdict, dataclass, replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal as D
from functools import partial
import json
import os
from pathlib import Path
import sqlite3
import stat
import sys
from time import monotonic

from .demo_dispatch import (APPROVAL_SECONDS, DemoDispatcher, DemoJournal, DispatchBlocked,
                            DispatchState, DispatchUncertain, Readback, ReadbackStatus, SendStatus)
from .demo_entry import (_EntryEvidence, _confirm_local, _journal_intent, _matches, _positive_ticket,
                         _receipt, _require_tty, clean_utc_day_budget, pinned_pilot_account)
from .instruments import BTCUSD
from .mt5_preflight import (DemoIdentity, PreflightError, PreflightPolicy, _call, _contract,
                            _demo_account_info, _field, _preflight_demo_entry, _require,
                            _require_current, _require_flat, _utc_now, _validate_policy, _xm_tick_time)
from .mt5_readonly import CONTACT_TIMEOUT_MS
from .signal import STEP

XM_SERVER = 'XMGlobal-MT5 9'
XM_BTC = 'BTCUSD#'
XM_OFFSETS = (120, 180)
_TICK_MAX = timedelta(seconds=5)
_STORAGE_NAME = 'ForexLab-XM-BTC-Pilot-v1'
_STORAGE_MAGIC = b'ForexLab-XM-BTC-Pilot-v1\n'


@dataclass(frozen=True)
class BtcScope:
    utc_day: date
    allow_weekday: bool
    offset_minutes: int
    broker_symbol: str
    filling: str

    @property
    def offset(self):
        return timedelta(minutes=self.offset_minutes)

    def check(self, server, now):
        _require(server == XM_SERVER, f'exact pilot server required: {XM_SERVER}')
        _require(self.broker_symbol == XM_BTC, f'explicit exact broker symbol required: {XM_BTC}')
        _require(self.filling == 'IOC', 'explicit IOC pilot approval is required')
        _require(type(self.offset_minutes) is int and self.offset_minutes in XM_OFFSETS,
                 'explicit XM broker UTC offset must be 120 or 180 minutes')
        _require(type(self.utc_day) is date and self.utc_day == now.date(), 'outside the pinned pilot UTC date')
        _require(type(self.allow_weekday) is bool and self.allow_weekday == (now.weekday() < 5),
                 'weekday pilot requires explicit opt-in on the pinned weekday only')

    def profile(self):
        if not self.allow_weekday:
            return BTCUSD
        hours = list(BTCUSD.hours_by_weekday)
        # The override applies only to this already-gated UTC date, with the Sunday cutoff.
        hours[self.utc_day.weekday()] = BTCUSD.hours_by_weekday[6]
        return replace(BTCUSD, hours_by_weekday=tuple(hours))

    def purpose(self):
        return json.dumps((_STORAGE_NAME, self.utc_day.isoformat(), self.allow_weekday, self.offset_minutes,
                           self.broker_symbol, self.filling), separators=(',', ':'))


def _history_bounds(midnight, now):
    # Integer epochs avoid implicit host-local conversion. Require empty account-wide history
    # over the union of UTC and XM wall-time interpretations, with boundary padding. An early
    # prior-day row blocks too; don't filter on its own possibly misinterpreted timestamp.
    padding = 60 * max(XM_OFFSETS) + 60
    return int(midnight.timestamp()) - padding, int(now.timestamp()) + padding


def preflight_btc_pilot(api, *, expected, scope, policy, clock=lambda: datetime.now(timezone.utc)):
    """No-send preflight on an explicitly pinned, already attached demo terminal."""
    _require(type(expected) is DemoIdentity and type(scope) is BtcScope, 'exact XM demo pilot pin is required')
    _require(type(policy) is PreflightPolicy and isinstance(policy.max_tick_age, timedelta)
             and timedelta(0) < policy.max_tick_age <= _TICK_MAX, 'XM broker UTC tick limit cannot exceed 5 seconds')

    def pinned_clock():
        now = _utc_now(clock)
        scope.check(expected.server, now)
        return now

    pinned_clock()
    return _preflight_demo_entry(
        api, expected, scope.profile(), XM_BTC,
        partial(clean_utc_day_budget, api, history_bounds=_history_bounds), policy, pinned_clock, True,
        xm_source_offset=scope.offset,
    )


class _XmEntry(_EntryEvidence):
    def __init__(self, api, executable, data_dir, account, policy, clock, scope):
        super().__init__(api, executable, data_dir, account, policy, clock)
        self.scope = scope
        self._guarded_order = None

    def _preflight(self, intent):
        _require(intent.symbol == BTCUSD.symbol and intent.action == 'entry', 'only the BTC entry intent is permitted')
        return preflight_btc_pilot(self.api, expected=self.expected, scope=self.scope, policy=self.policy,
                                  clock=self.clock)

    def _extra_context(self):
        return {'broker_utc_offset_minutes': self.scope.offset_minutes, 'weekday_exception': self.scope.allow_weekday,
                'venue_contract': asdict(self._last_checked.venue_contract)}

    def final_guard(self, order):
        self._guarded_order = None
        self._identity()
        checked = self._last_checked
        try:
            self.scope.check(self.account.server, _utc_now(self.clock))
            _require(checked.request == order.request, 'exact IOC request changed after journal reservation')
            budget = clean_utc_day_budget(self.api, self.expected, checked.currency, _utc_now(self.clock),
                                          history_bounds=_history_bounds)
            _require(budget.opening_equity == checked.opening_equity and budget.utc_day == self.scope.utc_day,
                     'clean UTC day changed after journal reservation')
            contract = _contract(_call(self.api, 'symbol_info', XM_BTC), XM_BTC, xm_ioc=True)
            _require(contract == checked.venue_contract, 'venue contract or protection limits changed after reservation')
            _require_flat(self.api)
            tick = _call(self.api, 'symbol_info_tick', XM_BTC)
            stamp = _xm_tick_time(tick, self.scope.offset)
            _require(stamp >= checked.quote_time and (_field(tick, 'bid'), _field(tick, 'ask'))
                     == (checked.bid, checked.ask), 'executable quote changed after journal reservation')
            account = _demo_account_info(self.api, self.expected)  # Last terminal IPC reads before send.
            _require(account.currency == checked.currency and _field(account, 'balance') == _field(account, 'equity')
                     == checked.opening_equity and _field(account, 'credit') == 0, 'clean UTC day account changed')
            now = _utc_now(self.clock)
            self.scope.check(self.account.server, now)
            _require(now >= checked.checked_at, 'UTC clock moved backward after journal reservation')
            _require_current(checked.signal, stamp, now, self.policy.max_tick_age)
        except PreflightError as error:
            raise DispatchBlocked(str(error)) from None
        self._guarded_order = order

    def send(self, order):
        if self._guarded_order is not order:
            raise DispatchBlocked('missing final XM demo guard')
        self._guarded_order = None
        # These are the exact fields sealed by preflight, excluding price/deviation (Market Execution).
        return _receipt(self.api.order_send(order.request))  # One call; dispatcher never retries.

    def read_back(self, order, receipt):
        partial = receipt.status is SendStatus.PARTIAL
        if (not partial and receipt.status is not SendStatus.DONE) or receipt.reference is None:
            return Readback(ReadbackStatus.MISSING)
        order_id, deal_id = map(int, receipt.reference.split('/'))
        req = order.request
        common = {key: req[key] for key in ('symbol', 'type', 'magic', 'comment')}
        protection = {key: req[key] for key in ('sl', 'tp')}
        missing = Readback(ReadbackStatus.MISSING)
        conflict = Readback(ReadbackStatus.CONFLICT)
        try:
            self._identity()
            currency = self._last_checked.currency
            if _demo_account_info(self.api, self.expected).currency != currency:
                return conflict
            orders = _call(self.api, 'history_orders_get', ticket=order_id)
            deals = _call(self.api, 'history_deals_get', ticket=order_id)  # MT5 filters by the ORDER ticket.
            positions = _call(self.api, 'positions_get')
            pending = _call(self.api, 'orders_get')
            if _demo_account_info(self.api, self.expected).currency != currency:
                return conflict
            if any(type(rows) is not tuple or not rows for rows in (orders, deals, positions)) or type(pending) is not tuple:
                return missing
            if pending or len(orders) != 1 or len(positions) != 1:
                return conflict
            history, position = orders[0], positions[0]
            position_id = getattr(history, 'position_id', None)
            ticket = getattr(position, 'ticket', None)
            if (not _positive_ticket(position_id) or not _positive_ticket(ticket)
                    or not _matches(history, dict(common, **protection, ticket=order_id, state=2 if partial else 4,
                                                  type_filling=req['type_filling'], volume_initial=req['volume']))
                    or not _matches(position, dict(common, **protection, identifier=position_id))):
                return conflict
            tickets = set()
            filled = D(0)
            for deal in deals:
                actual_deal = getattr(deal, 'ticket', None)
                volume = _field(deal, 'volume')
                if (not _positive_ticket(actual_deal) or actual_deal in tickets or volume <= 0
                        or not _matches(deal, dict(common, order=order_id, position_id=position_id, entry=0))):
                    return conflict
                tickets.add(actual_deal)
                filled += volume
            requested = D(str(req['volume']))
            unfilled = requested - filled
            valid_remaining = (D(0), unfilled) if partial else (D(0),)
            valid_fill = 0 < filled < requested if partial else filled == requested
            if (deal_id not in tickets or not valid_fill
                    or _field(position, 'volume') != filled or _field(history, 'volume_current') not in valid_remaining):
                return conflict
        except (DispatchBlocked, PreflightError):
            return conflict
        status = ReadbackStatus.VERIFIED_PARTIAL if partial else ReadbackStatus.VERIFIED
        return Readback(status, self.account, receipt.reference, ticket, position_id, format(filled, 'f'))


def _system_utc():
    return datetime.now(timezone.utc)


def _current_intent(now):
    closed = now.replace(minute=now.minute // 5 * 5, second=0, microsecond=0) - STEP
    return _journal_intent(BTCUSD.symbol, closed), closed


def _run_attached(api, executable, data_dir, account, scope, policy, *, journal=None,
                  clock=_system_utc, expiry_clock=monotonic, check_only=False):
    if not check_only:
        _require_tty()
        if type(journal) is not DemoJournal or journal.account != account:
            raise DispatchBlocked('fixed journal does not match the pinned demo account')
    port = _XmEntry(api, executable, data_dir, account, policy, clock, scope)
    now = _utc_now(clock)
    scope.check(account.server, now)
    if check_only:
        port._identity()
        return preflight_btc_pilot(api, expected=port.expected, scope=scope, policy=policy, clock=clock)
    intent, closed = _current_intent(now)
    journal.require_available(intent)
    dispatcher = DemoDispatcher(journal, port, clock=expiry_clock, final_guard=port.final_guard, request_symbol=XM_BTC)
    order = dispatcher.prepare(intent)
    print(f'DEMO order only: ONE IOC Market Execution attempt. Confirm within {APPROVAL_SECONDS} seconds.')
    print(f'Account pin: {account.login} / {account.server}: {account.terminal}')
    print(f'UTC date: {scope.utc_day.isoformat()} | OB-CRT signal bar open UTC: {closed.isoformat()}')
    print(order.canonical_request)
    print(order.review_context)
    _confirm_local()
    state = dispatcher.dispatch(dispatcher.approve(order))
    try:
        record = journal.record(intent)
    except (sqlite3.Error, DispatchBlocked):
        raise DispatchUncertain('could not read back the journal outcome; do not retry') from None
    if record is None or record.state is not state:
        raise DispatchUncertain('journal outcome is missing or changed; do not retry')
    return record


def _local_state_root():
    """Use the OS local profile folder, never a CLI path, the repo or the temp directory."""
    if sys.platform != 'win32':
        raise DispatchBlocked('the XM pilot requires Windows')
    import ctypes

    buffer = ctypes.create_unicode_buffer(32768)
    shell = ctypes.windll.shell32.SHGetFolderPathW
    shell.argtypes = (ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint, ctypes.c_wchar_p)
    shell.restype = ctypes.c_long
    if shell(None, 0x001C, None, 0, buffer) != 0:  # CSIDL_LOCAL_APPDATA, without CSIDL_FLAG_CREATE.
        raise DispatchBlocked('Windows LocalAppData directory is unavailable')
    root = Path(buffer.value)
    if not root.is_absolute() or not root.drive or root.drive.startswith('\\\\'):
        raise DispatchBlocked('the fixed XM pilot state requires a local Windows profile directory')
    return root


def _original_path(path, *, directory=False):
    info = path.lstat()
    expected = stat.S_ISDIR if directory else stat.S_ISREG
    if not expected(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400:
        raise DispatchBlocked('pilot journal paths must not be redirected or special files')
    if path.resolve(strict=True) != path or (not directory and info.st_nlink != 1):
        raise DispatchBlocked('pilot journal paths must not be redirected or hardlinked')


def _fixed_journal(root, account, scope, *, provision=False):
    marker = root / (_STORAGE_NAME + '.provisioned')
    directory = root / _STORAGE_NAME
    path = directory / 'one-attempt.sqlite3'
    args = {'purpose': scope.purpose()}
    try:
        _original_path(root, directory=True)
        if provision:
            # Exclusive marker persists independently of the database and directory.
            with marker.open('xb') as guard:
                guard.write(_STORAGE_MAGIC)
                guard.flush()
                os.fsync(guard.fileno())
            directory.mkdir(mode=0o700)
            _original_path(directory, directory=True)
            journal = DemoJournal.create(path, account, **args)
        else:
            journal = DemoJournal(path, account, **args)
        _original_path(marker)
        if marker.read_bytes() != _STORAGE_MAGIC:
            raise DispatchBlocked('fixed pilot journal provisioning marker does not match')
        _original_path(directory, directory=True)
        _original_path(path)
        return journal
    except FileExistsError:
        raise DispatchBlocked('fixed pilot journal already provisioned; no reset or replacement') from None
    except (OSError, sqlite3.Error, RuntimeError):
        raise DispatchBlocked('fixed pilot journal unavailable; never recreate or replace it after provisioning') from None


def configure_parser(parser):
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument('--provision-journal', action='store_true', help='pin the UTC date and account locally; never attach')
    modes.add_argument('--check-only', action='store_true', help='read broker preflight and order_check; never send')
    modes.add_argument('--execute-demo', action='store_true', help='review at a local TTY and consume at most one demo attempt')
    parser.add_argument('--terminal-exe', required=True, type=Path)
    parser.add_argument('--terminal-data-dir', required=True, type=Path)
    parser.add_argument('--demo-login', required=True, type=int)
    parser.add_argument('--server', required=True, choices=(XM_SERVER,))
    parser.add_argument('--broker-symbol', required=True, choices=(XM_BTC,))
    parser.add_argument('--fill', required=True, choices=('IOC',))
    parser.add_argument('--utc-date', required=True, help='one exact UTC date in YYYY-MM-DD form')
    parser.add_argument('--allow-weekday-on-pinned-date', action='store_true')
    parser.add_argument('--broker-utc-offset-minutes', type=int, choices=XM_OFFSETS, required=True)
    parser.add_argument('--max-spread', type=D, required=True, help='maximum spread in USD/BTC quote units')
    parser.add_argument('--entry-slippage-ticks', type=int, required=True)
    parser.add_argument('--exit-slippage-ticks', type=int, required=True)
    parser.add_argument('--round-trip-fee-per-lot', type=D, required=True, help='estimated in account currency')
    parser.add_argument('--cash-reserve', type=D, required=True, help='positive buffer in account currency')


def run_command(args):
    day = date.fromisoformat(args.utc_date)
    _require(day.isoformat() == args.utc_date, 'UTC date must be exactly YYYY-MM-DD')
    scope = BtcScope(day, args.allow_weekday_on_pinned_date, args.broker_utc_offset_minutes, args.broker_symbol, args.fill)
    scope.check(args.server, _utc_now(_system_utc))
    policy = PreflightPolicy(args.max_spread, args.entry_slippage_ticks, args.exit_slippage_ticks,
                             args.round_trip_fee_per_lot, args.cash_reserve)
    _validate_policy(policy)
    if not args.check_only:
        _require_tty()
    account = pinned_pilot_account(args.terminal_exe, args.terminal_data_dir, args.demo_login, args.server)
    if args.provision_journal:
        root = _local_state_root()
        print(f'Provision one fixed demo attempt for {account.login} / {account.server}, {day.isoformat()} UTC.')
        print(f'{account.terminal}; {XM_BTC} IOC, broker offset +{scope.offset_minutes} min; no terminal connection.')
        expires = monotonic() + APPROVAL_SECONDS
        _confirm_local()
        if monotonic() >= expires:
            raise DispatchBlocked('journal provisioning review expired')
        scope.check(args.server, _utc_now(_system_utc))
        journal = _fixed_journal(root, account, scope, provision=True)
        journal.require_available(_current_intent(_utc_now(_system_utc))[0])
        print('Fixed LocalAppData pilot journal provisioned. No order was sent.')
        return 0
    journal = None
    if args.execute_demo:
        journal = _fixed_journal(_local_state_root(), account, scope)
        journal.require_available(_current_intent(_utc_now(_system_utc))[0])
    if sys.platform != 'win32':
        raise DispatchBlocked('the XM pilot requires Windows')
    try:
        import MetaTrader5 as api
    except (ImportError, OSError):
        raise DispatchBlocked('optional MetaTrader5 Windows wheel unavailable; see README.md') from None
    # Pin was resolved without IPC. Never supply credentials, select a symbol or switch accounts.
    path = json.loads(account.terminal)[0]
    _require(_call(api, 'initialize', path, timeout=CONTACT_TIMEOUT_MS) is True, 'could not attach to the pinned MT5 terminal')
    try:
        result = _run_attached(api, args.terminal_exe, args.terminal_data_dir, account, scope, policy,
                               journal=journal, clock=_system_utc, check_only=args.check_only)
    finally:
        try:
            _call(api, 'shutdown')
        except PreflightError:
            print('MT5 IPC shutdown was not confirmed; check the terminal manually.', file=sys.stderr)
    if args.check_only:
        print('CHECK ONLY: current demo preflight passed; no order was sent.')
        print(json.dumps(dict(result.request), sort_keys=True))
        print(f'Modeled stop risk {result.risk} {result.currency}; cap {result.budget} {result.currency}.')
        return 0
    print(f'{result.state.value}: {result.detail or "entry, volume and protection verified"}; '
          f'order/deal={result.reference}; position ticket={result.position_ticket}; identifier={result.position_identifier}.')
    if result.state is DispatchState.HALTED:
        print('Attempt consumed. Do not retry or automatically close; reconcile actual positions, volume and SL/TP in MT5 now.')
        return 3
    print('Attempt consumed. Supervise the protected position in MT5; the app does not close or monitor it.')
    return 0
