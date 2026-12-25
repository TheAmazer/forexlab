"""Exact-symbol research parameters; never source broker contract metadata here."""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal as D
from types import MappingProxyType


@dataclass(frozen=True)
class Instrument:
    symbol: str
    hours_by_weekday: tuple[tuple[int, int] | None, ...]  # inclusive UTC hours, Monday first
    price_unit: str
    short_price_unit: str
    lot_unit: str
    units_per_lot: D
    prior_range: tuple[D, D]
    block_width: tuple[D, D]
    near_edge: D
    sweep: D
    reclaim: D
    stop_buffer: D
    stop_distance: tuple[D, D]
    baseline_cost: D
    stress_cost: D
    minimum_lot: D = D('0.01')
    lot_step: D = D('0.01')

    def allows_anchor(self, anchor: datetime) -> bool:
        hours = self.hours_by_weekday[anchor.weekday()]
        return hours is not None and hours[0] <= anchor.hour <= hours[1]


XAUUSD = Instrument(
    symbol='XAUUSD', hours_by_weekday=((7, 15),) * 5 + (None, None),
    price_unit='USD per troy ounce', short_price_unit='USD/oz', lot_unit='ounces', units_per_lot=D('100'),
    prior_range=(D('3.00'), D('25.00')), block_width=(D('0.30'), D('5.00')), near_edge=D('1.00'),
    sweep=D('0.50'), reclaim=D('0.25'), stop_buffer=D('0.50'), stop_distance=(D('1.00'), D('12.00')),
    baseline_cost=D('0.40'), stress_cost=D('0.80'),
)
BTCUSD = Instrument(
    symbol='BTCUSD', hours_by_weekday=(None,) * 5 + ((0, 23), (0, 22)),
    price_unit='USD per BTC', short_price_unit='USD/BTC', lot_unit='btc', units_per_lot=D('1'),
    prior_range=(D('100'), D('1000')), block_width=(D('10'), D('175')), near_edge=D('35'),
    sweep=D('15'), reclaim=D('7.50'), stop_buffer=D('15'), stop_distance=(D('30'), D('400')),
    baseline_cost=D('15'), stress_cost=D('30'),
)

PROFILES = MappingProxyType({p.symbol: p for p in (XAUUSD, BTCUSD)})
SYMBOL = XAUUSD.symbol  # backward-compatible default


def instrument(symbol: str) -> Instrument:
    try:
        return PROFILES[symbol]
    except (KeyError, TypeError):
        raise ValueError('only the exact symbol ' + ' or '.join(PROFILES) + ' is supported') from None