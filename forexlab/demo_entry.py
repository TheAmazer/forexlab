"""Shared first-entry evidence and local approval; the default port is simulation-only."""

from datetime import datetime, timezone
from decimal import Decimal as D
import json
from pathlib import Path
from secrets import token_hex
import sys
from time import monotonic

from .demo_dispatch import (
    AccountIdentity, CheckedOrder, DemoDispatcher, DispatchBlocked, DispatchState, IntentKey,
    Readback, ReadbackStatus, SendReceipt, SendStatus, _exact_label,
)
from .mt5_preflight import (
    AccountRiskBudget, DemoIdentity, PreflightError, _call, _demo_account_info, _field, _require,
    _require_current, _require_flat, _tick_time, _utc_now, preflight_demo_entry,
)
from .signal import STEP

_FAMILY = 'OB-CRT'
_RETURNS = {10009: SendStatus.DONE, 10010: SendStatus.PARTIAL, 10008: SendStatus.PLACED,
            10006: SendStatus.REJECTED}


def clean_utc_day_budget(api, expected, currency, now, *, history_bounds=None) -> AccountRiskBudget:
    """Anchor a first-trade budget only to successful, empty whole-account reads."""
    now = _utc_now(lambda: now)
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    bounds = (midnight, now) if history_bounds is None else history_bounds(midnight, now)

    def balance():
        account = _demo_account_info(api, expected)
        equity = _field(account, 'equity')
        _require(account.currency == currency and _field(account, 'credit') == 0
                 and _field(account, 'balance') == equity > 0,
                 'clean UTC day requires positive matching equity/balance and zero credit in the same currency')
        return equity

    opening = balance()
    _require_flat(api)
    for method in ('history_deals_get', 'history_orders_get'):
        rows = _call(api, method, *bounds)  # No symbol, ticket or type filter.
        _require(type(rows) is tuple and len(rows) == 0,
                 f'clean UTC day requires successful empty history: {method}')
    _require_flat(api)
    _require(balance() == opening, 'clean UTC day equity changed during history reconciliation')
    return AccountRiskBudget(expected.login, expected.server, currency, now.date(), opening * D('0.02'), opening)


def pinned_pilot_account(executable: Path, data_dir: Path, login: int, server: str) -> AccountIdentity:
    """Pin both filesystem identities in the test journal, not just the reported install directory."""
    if (not isinstance(executable, Path) or not isinstance(data_dir, Path)
            or not executable.is_absolute() or not data_dir.is_absolute()
            or executable.name.lower() != 'terminal64.exe'
            or type(login) is not int or login <= 0 or not _exact_label(server)):
        raise DispatchBlocked('require absolute terminal64.exe and data directory plus exact demo login/server')
    try:
        exe, profile = executable.resolve(strict=True), data_dir.resolve(strict=True)
        if exe.name.lower() == 'terminal64.exe' and exe.is_file() and profile.is_dir():
            return AccountIdentity(json.dumps([str(exe), str(profile)]), login, server, 'demo')
    except (OSError, RuntimeError, ValueError):
        pass
    raise DispatchBlocked('pinned terminal executable or data directory unavailable')


def _journal_intent(symbol, time):
    return IntentKey(symbol, _FAMILY, int(time.timestamp()), 'entry')


def _positive_ticket(value):
    return type(value) is int and 0 < value < 2**63


def _matches(row, fields):
    for name, expected in fields.items():
        actual = getattr(row, name, None)
        if type(expected) is float:
            if _field(row, name) != D(str(expected)):
                return False
        elif type(actual) is not type(expected) or actual != expected:
            return False
    return True


def _receipt(result):
    retcode = getattr(result, 'retcode', None)
    status = _RETURNS.get(retcode, SendStatus.UNKNOWN) if type(retcode) is int else SendStatus.UNKNOWN
    refs = (getattr(result, 'order', None), getattr(result, 'deal', None))
    reference = f'{refs[0]}/{refs[1]}' if all(map(_positive_ticket, refs)) else None
    return SendReceipt(status, reference)


class _EntryEvidence:
    """Shared review/evidence code; never connects or sends."""

    def __init__(self, api, executable, data_dir, account, policy, clock):
        self.api = api
        self.executable = executable
        self.data_dir = data_dir
        self.account = account
        self.policy = policy
        self.clock = clock
        self._last_checked = None
        paths = json.loads(account.terminal)
        self.expected = DemoIdentity(Path(paths[0]).parent, Path(paths[1]), account.login, account.server)

    def _identity(self):
        if pinned_pilot_account(self.executable, self.data_dir, self.account.login, self.account.server) != self.account:
            raise DispatchBlocked('terminal executable or data-directory pin changed')

    def _preflight(self, intent):
        return preflight_demo_entry(
            self.api, expected=self.expected, symbol=intent.symbol, policy=self.policy, clock=self.clock,
            budget_for=lambda *args: clean_utc_day_budget(self.api, *args), first_entry=True,
        )

    def _extra_context(self):
        return {}

    def preflight(self, intent):
        self._identity()
        try:
            checked = self._preflight(intent)
        except PreflightError as error:
            raise DispatchBlocked(str(error)) from None
        if _journal_intent(intent.symbol, checked.signal.time - STEP) != intent:
            raise DispatchBlocked('verified current strategy signal does not match the intent')
        self._last_checked = checked
        context = dict(currency=checked.currency, opening_equity=checked.opening_equity,
                       utc_day=checked.checked_at.date().isoformat(), bid=checked.bid, ask=checked.ask,
                       risk=checked.risk, budget=checked.budget, tier=checked.tier_fraction,
                       net_reward_risk=checked.net_reward_risk, margin_free=checked.projected_free_margin,
                       margin_level=checked.projected_margin_level, max_spread=self.policy.max_spread,
                       entry_slippage_ticks=self.policy.entry_slippage_ticks,
                       exit_slippage_ticks=self.policy.exit_slippage_ticks,
                       round_trip_fee_per_lot=self.policy.round_trip_fee_per_lot,
                       cash_reserve=self.policy.cash_reserve, max_tick_age=str(self.policy.max_tick_age))
        context.update(self._extra_context())
        return CheckedOrder(self.account, dict(checked.request), json.dumps(
            context, sort_keys=True, separators=(',', ':'), default=str))


class _InjectedEntry(_EntryEvidence):
    """Uses only read methods and the explicit stand-in-only simulate_entry method."""

    def final_guard(self, order):
        # Executed after the final on-disk check. These are the last IPC reads before the callback.
        self._identity()
        checked = self._last_checked
        try:
            tick = _call(self.api, 'symbol_info_tick', order.intent.symbol)
            stamp = _tick_time(tick)
            _require(stamp >= checked.quote_time and (_field(tick, 'bid'), _field(tick, 'ask'))
                     == (checked.bid, checked.ask), 'executable quote changed after journal reservation')
            budget = clean_utc_day_budget(self.api, self.expected, checked.currency, _utc_now(self.clock))
            _require(budget.opening_equity == checked.opening_equity and budget.utc_day == checked.checked_at.date(),
                     'clean UTC day account changed after journal reservation')
            now = _utc_now(self.clock)
            _require(now >= checked.checked_at, 'UTC clock moved backward after journal reservation')
            _require_current(checked.signal, stamp, now, self.policy.max_tick_age)
        except PreflightError as error:
            raise DispatchBlocked(str(error)) from None

    def send(self, order):
        return _receipt(self.api.simulate_entry(order.request))  # Stand-in only.

    def read_back(self, order, receipt):
        if receipt.status is not SendStatus.DONE or receipt.reference is None:
            return Readback(ReadbackStatus.MISSING)
        order_id, deal_id = map(int, receipt.reference.split('/'))
        req = order.request
        common = {key: req[key] for key in ('symbol', 'type', 'magic', 'comment')}
        protection = {key: req[key] for key in ('sl', 'tp')}
        try:
            self._identity()
            currency = json.loads(order.review_context)['currency']
            if _demo_account_info(self.api, self.expected).currency != currency:
                return Readback(ReadbackStatus.CONFLICT)
            orders = _call(self.api, 'history_orders_get', ticket=order_id)
            deals = _call(self.api, 'history_deals_get', ticket=order_id)
            positions = _call(self.api, 'positions_get')
            pending = _call(self.api, 'orders_get')
            if _demo_account_info(self.api, self.expected).currency != currency:
                return Readback(ReadbackStatus.CONFLICT)
            if any(type(rows) is not tuple or not rows for rows in (orders, deals, positions)) or type(pending) is not tuple:
                return Readback(ReadbackStatus.MISSING)
            if pending or any(len(rows) != 1 for rows in (orders, deals, positions)):
                return Readback(ReadbackStatus.CONFLICT)
            historical_order, deal, position = orders[0], deals[0], positions[0]
            position_id = getattr(historical_order, 'position_id', None)
            ticket = getattr(position, 'ticket', None)
            if (not _positive_ticket(position_id) or not _positive_ticket(ticket)
                    or not _matches(historical_order, dict(common, **protection, ticket=order_id, state=4,
                                                           type_filling=req['type_filling'], volume_current=0.0,
                                                           volume_initial=req['volume']))
                    or not _matches(deal, dict(common, ticket=deal_id, order=order_id, position_id=position_id,
                                               entry=0, volume=req['volume']))
                    or not _matches(position, dict(common, **protection, identifier=position_id,
                                                   volume=req['volume']))):
                return Readback(ReadbackStatus.CONFLICT)
        except (DispatchBlocked, PreflightError):
            return Readback(ReadbackStatus.CONFLICT)
        return Readback(ReadbackStatus.VERIFIED, self.account, receipt.reference, ticket, position_id)


def run_offline_demo_entry(api, journal, *, executable, data_dir, login, server, symbol, policy,
                           utc_clock=lambda: datetime.now(timezone.utc), expiry_clock=monotonic) -> DispatchState:
    """Review one strategy entry through a TTY, against an injected stand-in only.

    No broker connection, file provisioning, re-arming or real order method.
    """
    if not callable(getattr(api, 'simulate_entry', None)):
        raise DispatchBlocked('this pilot requires an injected stand-in; broker execution is unavailable')
    _require_tty()
    account = pinned_pilot_account(executable, data_dir, login, server)
    if journal.account != account:
        raise DispatchBlocked('journal does not match the pinned demo account')
    port = _InjectedEntry(api, executable, data_dir, account, policy, utc_clock)
    dispatcher = DemoDispatcher(journal, port, clock=expiry_clock, final_guard=port.final_guard)
    now = _utc_now(utc_clock)
    closed = now.replace(minute=now.minute // 5 * 5, second=0, microsecond=0) - STEP
    intent = _journal_intent(symbol, closed)
    journal.require_available(intent)
    order = dispatcher.prepare(intent)
    print('OFFLINE ONLY — no broker order. Review and confirm within 30 seconds.')
    print(f'Pinned demo {login} / {server}: {account.terminal}')
    print(f'{_FAMILY} signal bar open UTC: {closed.isoformat()}')
    print(order.canonical_request)
    print(order.review_context)
    _confirm_local()
    return dispatcher.dispatch(dispatcher.approve(order))


def _require_tty():
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        raise DispatchBlocked('local interactive confirmation requires a terminal on stdin and stdout')


def _confirm_local():
    _require_tty()
    challenge = 'CONFIRM ' + token_hex(8)
    print(f'Type exactly: {challenge}', flush=True)
    try:
        answer = input()
    except EOFError:
        raise DispatchBlocked('local confirmation was not entered') from None
    if answer != challenge:
        raise DispatchBlocked('exact local confirmation did not match')