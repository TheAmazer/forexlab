"""Deterministic, invented candles; not broker or historical data."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal as D

from .instruments import BTCUSD, SYMBOL, instrument
from .signal import Bar, STEP


def _scenario(anchor, short):
    def make(offset, opening, high, low, close):
        o, h, l, c = map(D, (opening, high, low, close))
        mirror = D('4608')
        prices = (mirror - o, mirror - l, mirror - h, mirror - c) if short else (o, h, l, c)
        return Bar(anchor + offset * STEP, *prices)

    prior = [make(i, '2304.00', '2305.50', '2303.50', '2304.75') for i in range(-36, 0)]
    prior[-13] = make(-13, '2301.10', '2301.25', '2300.25', '2300.50')
    prior[-12] = make(-12, '2301.90', '2308.00', '2301.75', '2306.50')
    prior += [make(0, '2303.25', '2304.25', '2300.75', '2302.25'),
              make(1, '2302.50', '2308.50', '2301.50', '2307.75')]
    return prior


def _shaped_fixture(first):
    filler = [Bar(first + i * STEP, '2304.00', '2305.50', '2303.50', '2304.75')
              for i in range(2, 12)]
    return _scenario(first, False) + filler + _scenario(first + timedelta(hours=4), True)


def demo_bars(*, symbol: str = SYMBOL) -> list[Bar]:
    profile = instrument(symbol)
    if profile is BTCUSD:
        # Saturday long and Sunday short, in a BTC-scale synthetic price range.
        first = datetime(2025, 1, 11, 23, tzinfo=timezone.utc)
        return [Bar(bar.time, *(D('100000') + (p - D('2300')) * 40
                                 for p in (bar.open, bar.high, bar.low, bar.close)))
                for bar in _shaped_fixture(first)]
    return _shaped_fixture(datetime(2025, 1, 6, 7, tzinfo=timezone.utc))
