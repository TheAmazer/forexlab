"""Research-only single-instrument replay in the selected profile's units."""

from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal as D
from typing import Iterable

from .instruments import Instrument, SYMBOL, XAUUSD, instrument
from .risk import DailyRisk, risk_fraction
from .signal import Bar, Event, Signal, STEP, make_setup

BASE_COST = XAUUSD.baseline_cost
STRESS_COST = XAUUSD.stress_cost
OZ_PER_LOT = XAUUSD.units_per_lot
LOT_STEP = XAUUSD.lot_step


@dataclass(frozen=True)
class Position:
    signal: Signal
    entry_time: datetime
    entry: D
    lots: D
    initial_risk_usd: D
    net_planned_reward_risk: D
    tier_fraction: D
    entry_equity_usd: D
    entry_budget_usd: D


@dataclass(frozen=True)
class Trade(Position):
    exit_bar_open: datetime
    exit: D
    reason: str
    cost_usd: D
    net_usd: D
    net_r: D


@dataclass(frozen=True)
class EntryRisk:
    bar_open: datetime
    signal_anchor: datetime
    reason: str
    equity_usd: D
    daily_loss_used_usd: D
    daily_remaining_usd: D
    entry_price: D | None
    net_planned_reward_risk: D | None = None
    tier_fraction: D | None = None
    entry_budget_usd: D | None = None
    budget_limiter: str | None = None
    minimum_lot_risk_usd: D | None = None
    lots: D | None = None
    proposed_risk_usd: D | None = None


@dataclass
class Replay:
    initial_equity: D
    equity: D
    cost: D
    events: list[Event] = field(default_factory=list)
    signals: list[Signal] = field(default_factory=list)
    trades: list[Trade] = field(default_factory=list)
    unresolved: Position | None = None
    pending: Signal | None = None
    as_of: datetime | None = None
    invalid_bars: int = 0
    profile: Instrument = XAUUSD
    risk_days: dict[date, DailyRisk] = field(default_factory=dict)
    risk_day_reserves: dict[date, D] = field(default_factory=dict)  # Open at day end or replay halt.
    entry_risk: list[EntryRisk] = field(default_factory=list)

    def log(self, time, state, reason, anchor=None):
        self.events.append(Event(time, state, reason, anchor))


def _entry(signal: Signal, time: datetime, bar: Bar | None, result: Replay,
           day: DailyRisk) -> tuple[Position | None, EntryRisk]:
    def decision(reason, **details):
        return EntryRisk(time, signal.anchor, reason, result.equity, day.loss_used, day.remaining,
                         bar.open if bar is not None else None, **details)

    if bar is None:
        return None, decision('next_open_unavailable')
    if not day.remaining:
        return None, decision('daily_loss_budget_exhausted', entry_budget_usd=D('0'),
                              budget_limiter='daily_remaining')
    if result.equity <= 0:
        return None, decision('nonpositive_realized_equity', entry_budget_usd=D('0'))
    price = bar.open
    if not signal.low < price < signal.high:
        return None, decision('entry_outside_prior_range')
    if signal.side == 'long':
        risk, reward = price - signal.stop, signal.target - price
    else:
        risk, reward = signal.stop - price, price - signal.target
    profile = result.profile
    if not profile.stop_distance[0] <= risk <= profile.stop_distance[1]:
        return None, decision('stop_distance_outside_limits')
    if reward < D('1.5') * risk:
        return None, decision('gross_reward_risk_below_1_5')
    all_in_stop = risk + result.cost
    net_reward_risk = (reward - result.cost) / all_in_stop
    tier = risk_fraction(net_reward_risk)
    details = dict(net_planned_reward_risk=net_reward_risk, tier_fraction=tier)
    if not tier:
        return None, decision('net_planned_reward_risk_below_1', entry_budget_usd=D('0'), **details)
    risk_per_step = all_in_stop * profile.units_per_lot * profile.lot_step
    budget = day.budget(result.equity, net_reward_risk)
    details.update(entry_budget_usd=budget,
                   budget_limiter='daily_remaining' if budget < result.equity * tier else 'trade_tier',
                   minimum_lot_risk_usd=all_in_stop * profile.units_per_lot * profile.minimum_lot)
    steps = budget // risk_per_step
    lots = steps * profile.lot_step
    if lots < profile.minimum_lot:
        return None, decision('minimum_lot_exceeds_risk_budget', **details)
    initial_risk = steps * risk_per_step
    return (Position(signal, time, price, lots, initial_risk, net_reward_risk, tier, result.equity, budget),
            decision('next_open', lots=lots, proposed_risk_usd=initial_risk, **details))


def _exit(position: Position, bar: Bar) -> tuple[D, str, datetime] | None:
    signal = position.signal
    long = signal.side == 'long'
    direction = 1 if long else -1
    adverse, favorable = (bar.low, bar.high) if long else (bar.high, bar.low)
    if direction * (bar.open - signal.stop) <= 0:
        return bar.open, 'gap_stop', bar.time
    if direction * (bar.open - signal.target) >= 0:
        return signal.target, 'gap_target', bar.time
    if bar.time >= position.entry_time + 12 * STEP:
        return bar.open, 'time_exit', bar.time
    if direction * (adverse - signal.stop) <= 0:
        return signal.stop, 'stop', bar.time + STEP
    if direction * (favorable - signal.target) >= 0:
        return signal.target, 'target', bar.time + STEP
    return None


def _grid(start: datetime, end: datetime):
    while start <= end:
        yield start
        start += STEP


def _anchor(time, book, result):
    setup, reason = make_setup(time, book, symbol=result.profile.symbol)
    if setup:
        result.events.append(Event(time, 'armed', 'frozen_zone_at_anchor', time,
                                   setup.low, setup.high, setup.zones.copy()))
    elif reason != 'outside_session':
        result.log(time, 'skip', reason, time)
    return setup


def replay(bars: Iterable[Bar], *, equity=D('10000'), cost=None, symbol: str = SYMBOL) -> Replay:
    profile = instrument(symbol)
    equity = D(str(equity))
    cost = profile.baseline_cost if cost is None else D(str(cost))
    if not equity.is_finite() or equity <= 0 or cost not in (profile.baseline_cost, profile.stress_cost):
        raise ValueError('use positive finite USD equity and a supported round-trip cost')
    result = Replay(equity, equity, cost, profile=profile)
    book = {}
    previous = None
    for bar in bars:
        if previous is not None and bar.time <= previous:
            raise ValueError('bars must be unique and strictly ascending')
        book[bar.time] = bar
        result.invalid_bars += not bar.valid
        previous = bar.time
    if not book:
        raise ValueError('no bars supplied')
    result.as_of = previous + STEP

    setup = position = None
    first = next(iter(book))
    day = DailyRisk(first.date(), result.equity)
    for time in _grid(first, previous):
        # The UTC-day anchor must precede even an exit at this slot's open.
        if time.date() != day.utc_date:
            if position:
                result.risk_day_reserves[day.utc_date] = position.initial_risk_usd
            day = day.roll(time.date(), result.equity)
        if position or result.pending:
            result.risk_days[day.utc_date] = day
        bar = book.get(time)
        unavailable = 'missing_bar' if bar is None else 'invalid_bar' if not bar.valid else None
        if position and unavailable:
            result.unresolved = position
            result.risk_day_reserves[day.utc_date] = position.initial_risk_usd
            result.as_of = time if bar is None else time + STEP
            result.log(result.as_of, 'unresolved', unavailable + '_with_open_position', position.signal.anchor)
            return result
        if time.minute == 0:
            setup = _anchor(time, book, result)
        if result.pending:
            signal = result.pending
            result.pending = None
            position, risk_decision = _entry(signal, time, None if unavailable else bar, result, day)
            result.entry_risk.append(risk_decision)
            result.log(time, 'entered' if position else 'skip', risk_decision.reason, signal.anchor)
        exit_fill = _exit(position, bar) if position else None
        if exit_fill:
            signal = position.signal
            price, reason, observed = exit_fill
            units = profile.units_per_lot * position.lots
            cost_usd = cost * units
            direction = 1 if signal.side == 'long' else -1
            net = direction * (price - position.entry) * units - cost_usd
            result.equity += net
            day.record(net)  # The bar open, not the observation timestamp, owns the exit.
            result.trades.append(Trade(signal, position.entry_time, position.entry, position.lots,
                                       position.initial_risk_usd, position.net_planned_reward_risk,
                                       position.tier_fraction, position.entry_equity_usd,
                                       position.entry_budget_usd, time, price, reason,
                                       cost_usd, net, net / position.initial_risk_usd))
            result.log(observed, 'exited', reason, signal.anchor)
            position = None
        if setup and setup.state == 'armed':
            if time >= setup.anchor + 11 * STEP:
                setup.state = 'signal_window_elapsed'
                result.log(time, 'skip', setup.state, setup.anchor)
                continue
            if unavailable:
                setup.state = unavailable
                result.log(time if bar is None else time + STEP, 'skip', unavailable, setup.anchor)
                continue
            signal = setup.inspect(bar, flat=position is None)
            result.events.extend(Event(time + STEP, 'touch', reason, setup.anchor, side=side)
                                 for side, reason in setup.touches)
            if signal:
                result.pending = signal
                result.signals.append(signal)
                result.log(signal.time, 'signal', 'first_touch_sweep_reclaim', signal.anchor)
            elif setup.state != 'armed':
                result.log(time + STEP, 'skip', setup.state, setup.anchor)
    result.risk_days[day.utc_date] = day
    if position:
        result.unresolved = position
        result.risk_day_reserves[day.utc_date] = position.initial_risk_usd
        result.log(previous + STEP, 'unresolved', 'end_of_input_with_open_position', position.signal.anchor)
    elif result.as_of.minute == 0:
        _anchor(result.as_of, book, result)
    elif setup and setup.state == 'armed' and previous + STEP == setup.anchor + 11 * STEP:
        result.log(previous + STEP, 'skip', 'signal_window_elapsed', setup.anchor)
    return result
