"""Closed-bar M5 setup and signal state, independent of execution."""

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import Decimal as D
from statistics import median
from typing import Mapping

from .instruments import Instrument, SYMBOL, XAUUSD, instrument

STEP = timedelta(minutes=5)
HOUR = timedelta(hours=1)


@dataclass(frozen=True)
class Bar:
    time: datetime
    open: D
    high: D
    low: D
    close: D

    def __post_init__(self):
        t = self.time
        if t.utcoffset() != timedelta(0) or t.minute % 5 or t.second or t.microsecond:
            raise ValueError('bar open must be UTC on the M5 grid')
        object.__setattr__(self, 'time', t.astimezone(timezone.utc))
        for field in ('open', 'high', 'low', 'close'):
            object.__setattr__(self, field, D(str(getattr(self, field))))

    @property
    def valid(self):
        return (all(p.is_finite() and p > 0 for p in (self.open, self.high, self.low, self.close))
                and self.low <= min(self.open, self.close) <= max(self.open, self.close) <= self.high)


@dataclass(frozen=True)
class Zone:
    low: D
    high: D
    block_open: datetime
    confirmed: datetime


@dataclass(frozen=True)
class Event:
    time: datetime
    state: str
    reason: str
    anchor: datetime | None
    prior_low: D | None = None
    prior_high: D | None = None
    zones: dict[str, Zone] | None = None
    side: str | None = None


@dataclass(frozen=True)
class Signal:
    anchor: datetime
    time: datetime  # close of the sweep candle
    side: str
    low: D
    high: D
    zone: Zone
    sweep_low: D
    sweep_high: D
    sweep_close: D
    stop: D
    target: D


@dataclass
class Setup:
    anchor: datetime
    low: D
    high: D
    zones: dict[str, Zone]
    state: str = 'armed'
    touches: list[tuple[str, str]] = field(default_factory=list)
    profile: Instrument = XAUUSD

    def inspect(self, bar: Bar, *, flat: bool) -> Signal | None:
        self.touches.clear()
        if self.state != 'armed' or not self.anchor <= bar.time < self.anchor + 11 * STEP:
            return None
        if not bar.valid:
            self.state = 'invalid_bar'
            return None
        sweep_long = bar.low <= self.low - self.profile.sweep
        sweep_short = bar.high >= self.high + self.profile.sweep
        if sweep_long and sweep_short:
            self.state = 'both_edges_swept'
            return None
        found = None
        for side, zone in tuple(self.zones.items()):
            long = side == 'long'
            if not (bar.low <= zone.high if long else bar.high >= zone.low):
                continue
            del self.zones[side]
            overlap = bar.low <= zone.high and bar.high >= zone.low
            swept = sweep_long if long else sweep_short
            if long:
                reclaimed = (bar.close >= zone.high
                             and self.low + self.profile.reclaim <= bar.close < self.high)
            else:
                reclaimed = (bar.close <= zone.low
                             and self.low < bar.close <= self.high - self.profile.reclaim)
            if not overlap:
                reason = 'gap_past_zone'
            elif not swept:
                reason = 'edge_not_swept'
            elif not reclaimed:
                reason = 'reclaim_not_met'
            elif not flat:
                reason = 'not_flat_at_close'
            else:
                reason = 'first_touch_sweep_reclaim'
                found = Signal(self.anchor, bar.time + STEP, side, self.low, self.high, zone,
                               bar.low, bar.high, bar.close,
                               bar.low - self.profile.stop_buffer if long else bar.high + self.profile.stop_buffer,
                               self.high if long else self.low)
            self.touches.append((side, reason))
        if found:
            self.state = 'signal'
            return found
        if not self.zones:
            self.state = 'zones_consumed'
        return None


def make_setup(anchor: datetime, bars: Mapping[datetime, Bar], *,
               symbol: str = SYMBOL) -> tuple[Setup | None, str]:
    return _make_setup(anchor, bars, instrument(symbol))


def _make_setup(anchor: datetime, bars: Mapping[datetime, Bar], profile: Instrument) -> tuple[Setup | None, str]:
    if anchor.utcoffset() != timedelta(0) or anchor.minute or anchor.second or anchor.microsecond:
        raise ValueError('anchor must be a UTC hour boundary')
    if not profile.allows_anchor(anchor):
        return None, 'outside_session'
    prior = [bars.get(anchor - i * STEP) for i in range(36, 0, -1)]
    if any(b is None or not b.valid for b in prior):
        return None, 'invalid_or_missing_lookback'
    low = min(b.low for b in prior[-12:])
    high = max(b.high for b in prior[-12:])
    if not profile.prior_range[0] <= high - low <= profile.prior_range[1]:
        return None, 'prior_range_outside_limits'
    zones: dict[str, Zone] = {}
    for i in range(len(prior) - 1, 9, -1):
        d, b = prior[i], prior[i - 1]
        confirmed = d.time + STEP
        if anchor - confirmed > 2 * HOUR:
            break
        if not profile.block_width[0] <= b.high - b.low <= profile.block_width[1]:
            continue
        body = abs(d.close - d.open)
        if body < D('1.5') * median(p.high - p.low for p in prior[i-10:i]):
            continue
        three = prior[i-3:i]
        after = prior[i+1:]
        if (b.close < b.open and d.close > d.open and d.close > max(p.high for p in three)
                and all(p.low > b.high for p in after)):
            side, edge = 'long', low
        elif (b.close > b.open and d.close < d.open and d.close < min(p.low for p in three)
                and all(p.high < b.low for p in after)):
            side, edge = 'short', high
        else:
            continue
        if max(b.low - edge, edge - b.high, D(0)) <= profile.near_edge:
            zones.setdefault(side, Zone(b.low, b.high, b.time, confirmed))
    if not zones:
        return None, 'no_fresh_near_zone'
    return Setup(anchor, low, high, zones, profile=profile), 'armed'
