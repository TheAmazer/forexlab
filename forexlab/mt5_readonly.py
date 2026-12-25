"""Optional read-only bridge; depends on an injected, pre-signed-in terminal API."""

from datetime import datetime, timedelta, timezone
from decimal import DecimalException
from operator import index
from pathlib import Path

from .feeds import Snapshot
from .instruments import Instrument, instrument
from .report import report_base
from .signal import Bar, Event, STEP, make_setup

REQUEST_BARS = 48
CONTACT_TIMEOUT_MS = 5000
# Explicit operator opt-in, only for this verified demo server and quote retrieval.
_READONLY_ALIASES = {('XMGlobal-MT5 9', 'XAUUSD'): 'GOLD.i#',
                     ('XMGlobal-MT5 9', 'BTCUSD'): 'BTCUSD#'}


class ReadOnlyMarketDataError(ValueError):
    """Demo and symbol were verified, but the prices could not be used."""

    def __init__(self, message: str, observed_at: datetime):
        super().__init__(message)
        self.observed_at = observed_at


def _call(method, *args, **kwargs):
    try:
        return method(*args, **kwargs)
    except Exception:
        raise ValueError('MT5 read-only API call failed') from None


class MT5ReadOnly:
    def __init__(self, api, executable: Path, login: int, server: str, *, clock=None):
        if (not executable.is_absolute() or executable.name.lower() != 'terminal64.exe'
                or not executable.is_file()):
            raise ValueError('specify the absolute path to an existing terminal64.exe')
        if type(login) is not int or login <= 0 or not server or not server.strip():
            raise ValueError('expected a positive demo login and an exact server')
        self._api = api
        self._path = executable.resolve()
        self._login = login
        self._server = server
        self._clock = clock or (lambda: datetime.now(timezone.utc))

    def snapshot(self, symbol: str, *, broker_symbol: str | None = None,
                 broker_utc_offset_minutes: int | None = None) -> Snapshot:
        profile = instrument(symbol)
        selected = profile.symbol
        if broker_utc_offset_minutes is not None and (
                self._server != 'XMGlobal-MT5 9' or broker_symbol is None
                or type(broker_utc_offset_minutes) is not int or broker_utc_offset_minutes not in (120, 180)):
            raise ValueError('broker UTC offset requires an explicit XM demo alias and a value of 120 or 180 minutes')
        offset = timedelta(minutes=broker_utc_offset_minutes or 0)
        if broker_symbol is not None:
            if _READONLY_ALIASES.get((self._server, profile.symbol)) != broker_symbol:
                raise ValueError('broker symbol is not allowlisted for this demo server and strategy symbol')
            selected = broker_symbol
        api = self._api
        # No login/password parameters or account switching, including on mismatch.
        if not _call(api.initialize, str(self._path), timeout=CONTACT_TIMEOUT_MS):
            raise ValueError('could not initialize the specified MT5 terminal')
        try:
            terminal = _call(api.terminal_info)
            if not getattr(terminal, 'connected', False):
                raise ValueError('the specified MT5 terminal is not connected')
            path = getattr(terminal, 'path', '')
            if not path or not Path(path).is_absolute() or Path(path).resolve() != self._path.parent:
                raise ValueError('MT5 terminal identity does not match the requested installation')
            if getattr(terminal, 'tradeapi_disabled', None) is not True:
                raise ValueError('external Python trading must be disabled in MT5: check Options → Experts → '
                                 'Disable algorithmic trading via external Python API, then click OK')
            account = _call(api.account_info)
            if (getattr(account, 'login', None) != self._login
                    or getattr(account, 'server', None) != self._server):
                raise ValueError('MT5 demo account identity does not match')
            demo_mode = getattr(api, 'ACCOUNT_TRADE_MODE_DEMO', None)
            trade_mode = getattr(account, 'trade_mode', None)
            if demo_mode is None or trade_mode is None or trade_mode != demo_mode:
                raise ValueError('MT5 account is not demo by trade mode')
            info = _call(api.symbol_info, selected)
            if getattr(info, 'name', None) != selected:
                hint = (_READONLY_ALIASES.get((self._server, profile.symbol))
                        if broker_symbol is None else None)
                guidance = f'; run with --broker-symbol "{hint}" for this server' if hint else ''
                raise ValueError(f'the exact symbol {selected} is not available in this terminal{guidance}')
            if broker_symbol is not None and getattr(info, 'currency_profit', None) != 'USD':
                raise ValueError('the mapped broker symbol does not report the expected USD profit currency')
            now = self._clock()
            if now.utcoffset() != timedelta(0):
                raise ValueError('the adapter requires a UTC clock')
            try:
                rows = _call(api.copy_rates_from_pos, selected, api.TIMEFRAME_M5, 1, REQUEST_BARS)
                if offset:
                    tick = _call(api.symbol_info_tick, selected)
                    now = self._clock()
                    _verify_broker_clock(tick, now, offset)
                return _normalize(rows, now, profile, source_offset=offset)
            except ValueError as error:
                raise ReadOnlyMarketDataError(str(error), now) from None
        finally:
            _call(api.shutdown)

    def inspect(self, symbol: str, *, broker_symbol: str | None = None,
                broker_utc_offset_minutes: int | None = None):
        """Report verified read-only status even when no closed-bar data can be used."""
        try:
            report = analyze_snapshot(self.snapshot(symbol, broker_symbol=broker_symbol,
                                                    broker_utc_offset_minutes=broker_utc_offset_minutes))
        except ReadOnlyMarketDataError as error:
            profile = instrument(symbol)
            decision = Event(error.observed_at, 'data_unavailable', str(error), None)
            report = {**report_base('mt5_demo_readonly', profile), 'as_of': error.observed_at,
                      'source_label': 'MT5 demo identity verified · no usable closed market data',
                      'execution': {'mode': 'read_only', 'state': 'data_unavailable',
                                    'real_orders_enabled': False},
                      'decision': decision, 'signals': [], 'trades': [], 'ledger': [decision]}
        report['broker_symbol'] = broker_symbol if broker_symbol is not None else symbol
        if report['execution']['state'] != 'data_unavailable':
            report['source_label'] = 'MT5 demo identity verified · closed market data only'
            if broker_utc_offset_minutes is not None:
                report['broker_utc_offset_minutes'] = broker_utc_offset_minutes
        return report


def _verify_broker_clock(tick, now: datetime, offset: timedelta):
    if now.utcoffset() != timedelta(0):
        raise ValueError('the adapter requires a UTC clock')
    try:
        seconds = index(tick.time)
        milliseconds = index(tick.time_msc)
        if seconds <= 0 or milliseconds // 1000 != seconds:
            raise ValueError('inconsistent source clock')
        stamp = datetime.fromtimestamp(seconds, tz=timezone.utc)
        stamp += timedelta(milliseconds=milliseconds % 1000) - offset
    except (AttributeError, TypeError, ValueError, OSError, OverflowError):
        raise ValueError('no valid broker tick timestamp to verify the requested UTC offset') from None
    age = now - stamp
    if not -timedelta(seconds=2) <= age <= timedelta(seconds=15):
        raise ValueError('latest broker tick is stale or ahead of UTC after the requested offset')


def _normalize(rows, now: datetime, profile: Instrument, *, source_offset: timedelta = timedelta(0)) -> Snapshot:
    if now.utcoffset() != timedelta(0):
        raise ValueError('the adapter requires a UTC clock')
    if rows is None or not len(rows):
        raise ValueError('MT5 returned no closed bars')
    clock_grid = now.replace(minute=now.minute // 5 * 5, second=0, microsecond=0)
    bars = []
    for row in rows:
        try:
            time = datetime.fromtimestamp(index(row['time']), tz=timezone.utc) - source_offset
            bar = Bar(time, *(row[k] for k in ('open', 'high', 'low', 'close')))
        except (TypeError, IndexError, KeyError, RuntimeError, DecimalException, OSError, OverflowError):
            raise ValueError('malformed MT5 bar') from None
        if not bar.valid:
            raise ValueError('MT5 returned invalid OHLC')
        if bars and bar.time <= bars[-1].time:
            raise ValueError('MT5 bars must be unique and strictly ascending')
        bars.append(bar)
    expected_open = clock_grid - STEP
    if bars[-1].time < expected_open:
        raise ValueError(f'MT5 closed data is stale: latest bar {bars[-1].time.isoformat()}, '
                         f'expected {expected_open.isoformat()}')
    if bars[-1].time > expected_open:
        raise ValueError(f'MT5 closed data is ahead of the expected UTC bar: latest bar '
                         f'{bars[-1].time.isoformat()}, expected {expected_open.isoformat()}')
    anchor = clock_grid.replace(minute=0)
    if profile.allows_anchor(anchor):
        required = anchor - 36 * STEP
        for bar in bars:
            if bar.time < required:
                continue
            if bar.time != required:
                raise ValueError('missing required contiguous MT5 bars')
            required += STEP
        if required != clock_grid:
            raise ValueError('missing required contiguous MT5 bars')
    return Snapshot(clock_grid, tuple(bars), profile.symbol)


def analyze_snapshot(snapshot: Snapshot):
    """Analyze the current UTC hour, not broker exposure or executable quotes."""
    profile = instrument(snapshot.symbol)
    anchor = snapshot.as_of.replace(minute=0)
    book = {bar.time: bar for bar in snapshot.bars}
    setup, reason = make_setup(anchor, book, symbol=profile.symbol)
    events = []
    signals = []
    if setup is None:
        events.append(Event(snapshot.as_of, 'skip', reason, anchor))
    else:
        events.append(Event(anchor, 'armed', 'frozen_zone_at_anchor', anchor,
                            setup.low, setup.high, setup.zones.copy()))
        for bar in snapshot.bars:
            # This tests only the market rule conditional on flat, not actual account state.
            signal = setup.inspect(bar, flat=True)
            events.extend(Event(bar.time + STEP, 'touch', reason, anchor, side=side)
                          for side, reason in setup.touches)
            if signal:
                events.append(Event(signal.time, 'market_candidate', 'first_touch_sweep_reclaim', anchor))
                signals.append(signal)
                break
            if setup.state != 'armed':
                events.append(Event(bar.time + STEP, 'skip', setup.state, anchor))
                break
        else:
            if snapshot.as_of >= anchor + 11 * STEP:
                events.append(Event(anchor + 11 * STEP, 'skip', 'signal_window_elapsed', anchor))
    return {**report_base('mt5_demo_readonly', profile), 'as_of': snapshot.as_of,
            'execution': {'mode': 'read_only', 'state': 'broker_exposure_not_inspected',
                          'real_orders_enabled': False},
            'decision': events[-1], 'signals': signals, 'trades': [], 'ledger': events}
