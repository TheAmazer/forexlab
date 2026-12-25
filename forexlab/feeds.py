"""Strict single-symbol CSV input/output, and the adapter's market-data boundary."""

import csv
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Iterable, Protocol

from .instruments import SYMBOL, instrument
from .signal import Bar

FIELDS = ('symbol', 'time', 'open', 'high', 'low', 'close')


def _price(raw: str) -> Decimal:
    try:
        return Decimal(raw)
    except InvalidOperation:
        return Decimal('NaN')  # keep its timestamp; the engine must see the outage


def read_csv(path: Path, *, symbol: str = SYMBOL) -> Iterable[Bar]:
    selected = instrument(symbol)
    with path.open(encoding='utf-8-sig', newline='') as file:
        rows = csv.DictReader(file, strict=True)
        if tuple(rows.fieldnames or ()) != FIELDS:
            raise ValueError('CSV header must be ' + ','.join(FIELDS))
        previous = None
        for row in rows:
            try:
                if None in row or any(value is None for value in row.values()):
                    raise ValueError('wrong number of columns')
                if row['symbol'] != selected.symbol:
                    raise ValueError(f'expected the exact symbol {selected.symbol} on every CSV row')
                timestamp = row['time']
                if 'T' not in timestamp or not timestamp.endswith(('Z', '+00:00')):
                    raise ValueError('use ISO 8601 UTC timestamps with T and Z or +00:00')
                parsed = datetime.fromisoformat(timestamp.removesuffix('Z') + '+00:00'
                                                if timestamp.endswith('Z') else timestamp)
                bar = Bar(parsed, *(_price(row[name]) for name in FIELDS[2:]))
                if previous is not None and bar.time <= previous:
                    raise ValueError('bar opens must be unique and strictly ascending')
                previous = bar.time
            except ValueError as exc:
                raise ValueError(f'CSV line {rows.line_num}: {exc}') from None
            yield bar


def write_csv(path: Path, bars: Iterable[Bar], *, symbol: str = SYMBOL):
    selected = instrument(symbol)
    with path.open('w', encoding='utf-8', newline='') as file:
        writer = csv.writer(file)
        writer.writerow(FIELDS)
        for bar in bars:
            writer.writerow((selected.symbol, bar.time.isoformat().replace('+00:00', 'Z'),
                             bar.open, bar.high, bar.low, bar.close))


@dataclass(frozen=True)
class Snapshot:
    as_of: datetime
    bars: tuple[Bar, ...]
    symbol: str = SYMBOL


class ClosedBarFeed(Protocol):
    def snapshot(self, symbol: str) -> Snapshot:
        """Read exact-symbol closed market data; no execution capability."""
