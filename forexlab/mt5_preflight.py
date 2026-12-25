"""Offline-testable MT5 demo entry preflight. No connection or dispatch API."""

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal as D, DecimalException
from pathlib import Path
from types import MappingProxyType
from typing import Callable, Mapping

from .instruments import instrument
from .mt5_readonly import REQUEST_BARS, _normalize
from .risk import risk_fraction
from .signal import Signal, STEP, _make_setup

_DEMO_MODE = 0
_RETAIL_HEDGING = 2
_TRADE_MODE_FULL = 4
_MARKET_SL_TP = 1 | 16 | 32  # SYMBOL_ORDER_MARKET | SYMBOL_ORDER_SL | SYMBOL_ORDER_TP
_SYMBOL_FILLING_FOK = 1  # Distinct from ORDER_FILLING_FOK (request value 0).
_PRICED_EXECUTION = (0, 1)  # Request, Instant
_UNPRICED_EXECUTION = (2, 3)  # Market, Exchange
_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
PILOT_MAGIC = 0x4F424352
PILOT_COMMENT = 'forexlab-obcrt-first-v1'


class PreflightError(ValueError):
    """No usable entry request was validated."""


@dataclass(frozen=True)
class DemoIdentity:
    """Operator-verified installation and profile directories of the attached terminal."""

    terminal_dir: Path
    data_dir: Path
    login: int
    server: str


@dataclass(frozen=True)
class AccountRiskBudget:
    """Provider attestation of remaining, reconciled account-wide budget in account currency.

    The provider must account for UTC opening equity, losses, exposure reserves,
    drawdown and any applicable halts. Return None if blocked or uncertain.
    Preflight does not read history, compute the daily budget or reserve it.
    """

    login: int
    server: str
    currency: str
    utc_day: date
    remaining: D
    opening_equity: D | None = None


@dataclass(frozen=True)
class PreflightPolicy:
    """Illustrative costs: spread in quote units, fees/reserve in account currency.

    Entry and exit allowances are in broker ticks; the exit allowance applies to
    both stop and target scenarios. These estimates are not fill or loss limits.
    """

    max_spread: D
    entry_slippage_ticks: int
    exit_slippage_ticks: int
    round_trip_fee_per_lot: D
    cash_reserve: D
    max_tick_age: timedelta = timedelta(seconds=5)


@dataclass(frozen=True)
class CheckedEntry:
    signal: Signal
    request: Mapping[str, str | float | int]
    quote_time: datetime
    checked_at: datetime
    currency: str
    risk: D
    budget: D
    tier_fraction: D
    net_reward_risk: D
    projected_free_margin: D
    projected_margin_level: D
    bid: D
    ask: D
    opening_equity: D | None
    venue_contract: '_Contract'


@dataclass(frozen=True)
class _Contract:
    point: D
    tick_size: D
    minimum_volume: D
    contract_size: D
    volume_step: D
    volume_max: D
    volume_limit: D
    protection_distance: D
    priced: bool


BudgetProvider = Callable[[DemoIdentity, str, datetime], AccountRiskBudget | None]


def _require(condition, message):
    if not condition:
        raise PreflightError(message)


def _call(api, method, *args, **kwargs):
    try:
        return getattr(api, method)(*args, **kwargs)
    except Exception:
        raise PreflightError(f'MT5 {method} unavailable') from None


def _binding_enum(api, name, expected):
    value = getattr(api, name, None)
    _require(_int(value) and value == expected, f'missing or invalid MT5 binding constant {name}')
    return value


def _flag(obj, field, expected):
    return getattr(obj, field, None) is expected


def _int(value):
    return type(value) is int


def _number(value, field):
    _require(type(value) in (int, float, D), f'invalid or missing {field}')
    number = D(str(value))
    _require(number.is_finite(), f'invalid or missing {field}')
    return number


def _field(obj, name):
    return _number(getattr(obj, name, None), name)


def _validate_policy(policy):
    _require(isinstance(policy, PreflightPolicy), 'preflight policy is required')
    _require(_number(policy.max_spread, 'policy maximum spread') > 0
             and _number(policy.round_trip_fee_per_lot, 'policy round-trip fee') >= 0
             and _number(policy.cash_reserve, 'policy cash reserve') > 0
             and all(_int(ticks) and ticks > 0 for ticks in (policy.entry_slippage_ticks, policy.exit_slippage_ticks))
             and isinstance(policy.max_tick_age, timedelta)
             and timedelta(0) < policy.max_tick_age <= timedelta(seconds=30), 'invalid preflight policy')


def _same_directory(actual, expected):
    if not isinstance(actual, (Path, str)) or not isinstance(expected, Path):
        return False
    try:
        return Path(actual).is_absolute() and expected.is_absolute() and Path(actual).resolve() == expected.resolve()
    except (OSError, RuntimeError, ValueError):
        return False


def _demo_account_info(api, expected):
    _require(isinstance(expected, DemoIdentity) and _int(expected.login) and expected.login > 0
             and isinstance(expected.server, str) and expected.server.strip(), 'invalid expected demo identity')
    terminal = _call(api, 'terminal_info')
    _require(_same_directory(getattr(terminal, 'path', None), expected.terminal_dir)
             and _same_directory(getattr(terminal, 'data_path', None), expected.data_dir),
             'MT5 terminal identity does not match the verified installation and profile')
    _require(_flag(terminal, 'connected', True) and _flag(terminal, 'trade_allowed', True)
             and _flag(terminal, 'tradeapi_disabled', False), 'MT5 terminal or external trading is not enabled')
    account = _call(api, 'account_info')
    login, server = getattr(account, 'login', None), getattr(account, 'server', None)
    _require(_int(login) and login == expected.login and server == expected.server,
             'MT5 account identity does not match the verified demo identity')
    demo, actual = getattr(api, 'ACCOUNT_TRADE_MODE_DEMO', None), getattr(account, 'trade_mode', None)
    _require(_int(demo) and _int(actual) and demo == actual == _DEMO_MODE, 'MT5 account is not demo by trade mode')
    mode = getattr(account, 'margin_mode', None)
    _require(_int(mode) and mode == _RETAIL_HEDGING, 'only MT5 retail hedging margin mode is supported')
    _require(_flag(account, 'trade_allowed', True) and _flag(account, 'trade_expert', True),
             'MT5 account or programmatic trading is not enabled')
    currency = getattr(account, 'currency', None)
    _require(isinstance(currency, str) and currency and currency == currency.strip(), 'missing MT5 account currency')
    equity = _number(getattr(account, 'equity', None), 'account equity')
    _require(equity > 0, 'MT5 account equity must be positive')
    return account


def _demo_account(api, expected):
    account = _demo_account_info(api, expected)
    return account.currency, _field(account, 'equity')


def _require_flat(api):
    for method in ('positions_get', 'orders_get'):
        entries = _call(api, method)  # Deliberately unfiltered: no symbol, group or ticket.
        _require(isinstance(entries, tuple) and len(entries) == 0,
                 f'MT5 whole account flatness not established: {method}')


def _utc_now(clock):
    try:
        now = clock()
        if isinstance(now, datetime) and now.utcoffset() == timedelta(0):
            return now.astimezone(timezone.utc)
    except Exception:
        pass
    raise PreflightError('preflight requires a valid UTC clock')


def _budget_remaining(provider, expected, currency, now):
    try:
        estimate = provider(expected, currency, now)
    except PreflightError:
        raise  # A first-party guard already supplied a safe, actionable reason.
    except Exception:
        raise PreflightError('account-wide budget provider unavailable') from None
    _require(isinstance(estimate, AccountRiskBudget) and _int(estimate.login)
             and (estimate.login, estimate.server, estimate.currency, estimate.utc_day)
             == (expected.login, expected.server, currency, now.date()),
             'no reconciled account-wide budget for this account, currency and UTC day')
    remaining = _number(estimate.remaining, 'account-wide budget')
    _require(remaining > 0, 'account-wide budget exhausted')
    opening = estimate.opening_equity
    if opening is not None:
        opening = _number(opening, 'account-wide opening equity')
        _require(opening > 0 and remaining <= opening * D('0.02'), 'invalid UTC opening-equity budget')
    return remaining, opening


def _candidate(rows, now, profile, source_offset=timedelta(0)):
    try:
        snapshot = _normalize(rows, now, profile, source_offset=source_offset)
    except ValueError as error:
        raise PreflightError(str(error)) from None
    except (TypeError, DecimalException, OverflowError):
        raise PreflightError('malformed MT5 closed bars') from None
    anchor = snapshot.as_of.replace(minute=0)
    setup, reason = _make_setup(anchor, {bar.time: bar for bar in snapshot.bars}, profile)
    _require(setup is not None, f'no current strategy candidate: {reason}')
    for bar in snapshot.bars:
        signal = setup.inspect(bar, flat=True)
        if signal is not None:
            _require(signal.time == snapshot.as_of, 'strategy candidate is no longer current')
            return signal
    raise PreflightError('no current strategy candidate')


def _contract(info, symbol, *, xm_ioc=False):
    _require(getattr(info, 'name', None) == symbol and _flag(info, 'custom', False)
             and _flag(info, 'select', True), 'exact broker symbol is unavailable or not selected')
    mode, allowed = getattr(info, 'trade_mode', None), getattr(info, 'order_mode', None)
    _require(_int(mode) and mode == _TRADE_MODE_FULL and _int(allowed) and allowed >= 0
             and allowed & _MARKET_SL_TP == _MARKET_SL_TP, 'symbol does not allow market entry with SL and TP')
    point, tick, size = (_field(info, name) for name in ('point', 'trade_tick_size', 'trade_contract_size'))
    _require(point > 0 and tick >= point and tick % point == 0 and size > 0,
             'invalid broker tick/contract specification')
    minimum, step = _field(info, 'volume_min'), _field(info, 'volume_step')
    maximum, limit = _field(info, 'volume_max'), _field(info, 'volume_limit')
    _require(0 < step <= minimum <= maximum and minimum % step == 0 and (limit == 0 or limit >= minimum),
             'invalid broker volume specification for a minimum-lot entry')
    levels = [getattr(info, name, None) for name in ('trade_stops_level', 'trade_freeze_level')]
    _require(all(_int(level) and level >= 0 for level in levels), 'invalid broker stop/freeze levels')
    execution, filling = getattr(info, 'trade_exemode', None), getattr(info, 'filling_mode', None)
    _require(_int(execution) and execution in _PRICED_EXECUTION + _UNPRICED_EXECUTION,
             'unsupported or missing MT5 execution mode')
    priced = execution in _PRICED_EXECUTION
    if xm_ioc:
        # Verify the observed broker capability mask, not the ORDER_FILLING_IOC request enum (1).
        _require(_int(filling) and filling == 2 and execution == 2,
                 'XM BTCUSD# requires Market Execution and the exact IOC-only capability mask (2)')
        _require(allowed == 127 and getattr(info, 'currency_profit', None) == 'USD'
                 and minimum == step == tick == D('0.01'), 'XM BTCUSD# venue contract changed')
    else:
        _require(_int(filling) and filling >= 0 and (priced or filling & _SYMBOL_FILLING_FOK),
                 'symbol does not support FOK in this execution mode')
    return _Contract(point, tick, minimum, size, step, maximum, limit, max(levels) * point, priced)


def _require_current(signal, quote_time, now, max_tick_age):
    _require(signal.time <= now < signal.time + STEP, 'strategy candidate is no longer current')
    _require(signal.time <= quote_time <= now and now - quote_time <= max_tick_age,
             'executable tick is stale, future-dated or predates the signal')


def _tick_time(tick):
    stamp = getattr(tick, 'time_msc', None)
    _require(_int(stamp) and stamp > 0, 'invalid executable tick timestamp')
    try:
        return _EPOCH + timedelta(milliseconds=stamp)
    except OverflowError:
        raise PreflightError('invalid executable tick timestamp') from None


def _xm_tick_time(tick, source_offset):
    stamp = _tick_time(tick)
    seconds = getattr(tick, 'time', None)
    _require(_int(seconds) and seconds > 0 and tick.time_msc // 1000 == seconds,
             'inconsistent XM broker clock in tick time and time_msc')
    return stamp - source_offset


def _quote(tick, now, signal, contract, policy, tick_time=_tick_time):
    quote_time = tick_time(tick)
    _require_current(signal, quote_time, now, policy.max_tick_age)
    bid, ask = _field(tick, 'bid'), _field(tick, 'ask')
    _require(0 < bid < ask and ask - bid <= _field(policy, 'max_spread'), 'invalid bid/ask or excessive spread')
    _require(all(price > 0 and price % contract.tick_size == 0 for price in (bid, ask, signal.stop, signal.target)),
             'quote or strategy protection is outside the broker tick grid')
    direction = 1 if signal.side == 'long' else -1
    closing = bid if direction == 1 else ask
    stop_gap, target_gap = direction * (closing - signal.stop), direction * (signal.target - closing)
    _require(min(stop_gap, target_gap) > 0 and min(stop_gap, target_gap) >= contract.protection_distance,
             'broker stop or target distance is insufficient')
    return (ask if direction == 1 else bid), direction, quote_time, bid, ask


def _strategy_geometry(profile, signal, direction, price):
    _require(signal.low < price < signal.high, 'executable or modeled entry outside the prior range')
    stop_distance = direction * (price - signal.stop)
    _require(profile.stop_distance[0] <= stop_distance <= profile.stop_distance[1],
             'strategy stop distance is outside limits')
    _require(direction * (signal.target - price) >= D('1.5') * stop_distance, 'gross reward/risk below 1.5')


def _checked_margin(api, request):
    checked = _call(api, 'order_check', request.copy())
    retcode = getattr(checked, 'retcode', None)
    _require(_int(retcode) and retcode == 0, 'MT5 order_check did not return success (retcode 0)')
    echo = getattr(checked, 'request', None)
    for field, expected in request.items():
        actual = getattr(echo, field, None)
        same_type = (type(actual) is type(expected) if not isinstance(expected, float)
                     else type(actual) in (int, float))
        _require(same_type and actual == expected, f'MT5 order_check request echo mismatch: {field}')
    # MT5 expands omitted fields to zero/empty defaults. Refuse unexpected targets or price constraints.
    defaults = {'order': 0, 'position': 0, 'position_by': 0, 'magic': 0, 'stoplimit': 0,
                'price': 0, 'deviation': 0, 'type_time': 0, 'expiration': 0, 'comment': ''}
    for field, default in defaults.items():
        if field not in request:
            _require(getattr(echo, field, default) == default, f'MT5 order_check request echo mismatch: {field}')
    equity = _number(getattr(checked, 'equity', None), 'projected margin equity')
    margin, free, level = (_field(checked, name) for name in ('margin', 'margin_free', 'margin_level'))
    _require(0 < margin <= equity / 2 <= free <= equity and level >= 200,
             'MT5 order_check projected margin is below the preflight buffer')
    return free, level


def preflight_demo_entry(api, *, expected: DemoIdentity, symbol: str,
                         budget_for: BudgetProvider, policy: PreflightPolicy,
                         clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
                         first_entry: bool = False) -> CheckedEntry:
    """Check one broker-minimum entry with an already attached, injected MT5 API.

    This is a snapshot, not an approval or a guarantee of execution. It does not
    own the connection, daily budget, authorization, journal or dispatch.
    """
    try:
        profile = instrument(symbol)
    except ValueError as error:
        raise PreflightError(str(error)) from None
    return _preflight_demo_entry(api, expected, profile, symbol, budget_for, policy, clock, first_entry)


def _preflight_demo_entry(api, expected, profile, symbol, budget_for, policy, clock, first_entry, *,
                          xm_source_offset=None):
    xm_ioc = xm_source_offset is not None  # Only the dedicated XM scope calls this private path.
    offset = xm_source_offset or timedelta(0)
    tick_time = (lambda tick: _xm_tick_time(tick, offset)) if xm_ioc else _tick_time
    _validate_policy(policy)
    currency, equity = _demo_account(api, expected)
    _require_flat(api)
    now = _utc_now(clock)
    _require(profile.allows_anchor(now) and now.minute >= 5, 'outside the strategy UTC entry schedule')
    remaining, opening_equity = _budget_remaining(budget_for, expected, currency, now)
    if first_entry:
        _require(opening_equity == equity, 'clean UTC day opening equity differs from current equity')
    info = _call(api, 'symbol_info', symbol)
    contract = _contract(info, symbol, xm_ioc=xm_ioc)
    timeframe = _binding_enum(api, 'TIMEFRAME_M5', 5)
    action = _binding_enum(api, 'TRADE_ACTION_DEAL', 1)
    filling = _binding_enum(api, 'ORDER_FILLING_IOC', 1) if xm_ioc else _binding_enum(api, 'ORDER_FILLING_FOK', 0)
    rows = _call(api, 'copy_rates_from_pos', symbol, timeframe, 1, REQUEST_BARS)
    tick = _call(api, 'symbol_info_tick', symbol)
    observed_at = _utc_now(clock)
    if xm_ioc:
        _require(now <= observed_at, 'UTC clock moved backward during XM preflight')
        _require(timedelta(0) <= observed_at - tick_time(tick) <= policy.max_tick_age,
                 'corrected XM tick is stale or ahead of system UTC; verify the host clock and broker offset')
    signal = _candidate(rows, now, profile, offset)
    quote, direction, quote_time, bid, ask = _quote(tick, observed_at, signal, contract, policy, tick_time)
    order_type = (_binding_enum(api, 'ORDER_TYPE_BUY', 0) if direction == 1
                  else _binding_enum(api, 'ORDER_TYPE_SELL', 1))
    tick_size, volume = contract.tick_size, contract.minimum_volume
    adverse_entry = quote + direction * tick_size * policy.entry_slippage_ticks
    exit_shift = direction * tick_size * policy.exit_slippage_ticks
    _strategy_geometry(profile, signal, direction, quote)
    _strategy_geometry(profile, signal, direction, adverse_entry)
    _require(min(signal.stop - exit_shift, signal.target - exit_shift) > 0, 'invalid adverse exit price')
    fees_and_reserve = _field(policy, 'round_trip_fee_per_lot') * volume + _field(policy, 'cash_reserve')

    def profit(exit_price):
        value = _call(api, 'order_calc_profit', order_type, symbol, float(volume),
                      float(adverse_entry), float(exit_price))
        return _number(value, 'MT5 order_calc_profit result')

    stop_result = profit(signal.stop - exit_shift)
    _require(stop_result < 0, 'MT5 order_calc_profit did not report a stop loss')
    target_result = profit(signal.target - exit_shift)
    _require(target_result > 0, 'MT5 order_calc_profit did not report target profit')
    risk = -stop_result + fees_and_reserve
    reward = target_result - fees_and_reserve
    net_rr = reward / risk
    fraction = risk_fraction(net_rr)
    _require(fraction > 0, 'net planned reward/risk below 1.0')
    budget = min(remaining, equity * fraction)
    _require(risk <= budget, 'minimum lot exceeds the risk budget')
    request = {'action': action, 'symbol': symbol, 'volume': float(volume),
               'type': order_type, 'sl': float(signal.stop), 'tp': float(signal.target),
               'type_filling': filling}
    if first_entry:
        request.update(magic=PILOT_MAGIC, comment=PILOT_COMMENT)
    if contract.priced:
        request.update(price=float(quote), deviation=int(policy.entry_slippage_ticks * tick_size / contract.point))

    def recheck(previous, budget):
        account = _demo_account_info(api, expected)
        current_equity = _field(account, 'equity')
        _require(account.currency == currency, 'account currency changed during preflight')
        if first_entry:
            _require(_field(account, 'balance') == current_equity == opening_equity
                     and _field(account, 'credit') == 0, 'clean UTC day account changed during preflight')
        _require_flat(api)
        budget = min(budget, current_equity * fraction)
        _require(risk <= budget, 'minimum lot exceeds the updated risk budget')
        current = _utc_now(clock)
        _require(current >= previous, 'UTC clock moved backward during preflight')
        _require_current(signal, quote_time, current, policy.max_tick_age)
        return current, budget

    before_check, budget = recheck(observed_at, budget)
    margin_free, margin_level = _checked_margin(api, request)
    checked_at, budget = recheck(before_check, budget)
    if first_entry:
        latest = _call(api, 'symbol_info_tick', symbol)
        checked_at, budget = recheck(checked_at, budget)
        _, _, latest_time, latest_bid, latest_ask = _quote(latest, checked_at, signal, contract, policy, tick_time)
        _require(latest_time >= quote_time and (latest_bid, latest_ask) == (bid, ask),
                 'executable quote changed during order_check')
        # Last IPC reads before returning the exact checked request: terminal and account.
        account = _demo_account_info(api, expected)
        _require(account.currency == currency and _field(account, 'balance') == _field(account, 'equity')
                 == opening_equity and _field(account, 'credit') == 0, 'clean UTC day account changed during preflight')
        final_time = _utc_now(clock)
        _require(final_time >= checked_at, 'UTC clock moved backward during preflight')
        _require_current(signal, latest_time, final_time, policy.max_tick_age)
        checked_at, quote_time = final_time, latest_time
    return CheckedEntry(signal, MappingProxyType(request), quote_time, checked_at, currency, risk,
                        budget, fraction, net_rr, margin_free, margin_level, bid, ask, opening_equity, contract)
