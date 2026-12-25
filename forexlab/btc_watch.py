"""One-session XM BTCUSD# setup alerts. No approval, journal or order access."""
import argparse
from dataclasses import replace
from datetime import date, datetime, timezone
from pathlib import Path
import sys
from time import sleep

from .instruments import BTCUSD
from .mt5_readonly import MT5ReadOnly, ReadOnlyMarketDataError
from .signal import _make_setup

SERVER = 'XMGlobal-MT5 9'
BROKER_SYMBOL = 'BTCUSD#'
POLL_SECONDS = 10


def _now():
    return datetime.now(timezone.utc)


def watch(read_snapshot, utc_day, *, weekday, clock=_now, pause=sleep, emit=print, once=False):
    profile = BTCUSD
    if weekday and utc_day.weekday() < 5:
        hours = list(profile.hours_by_weekday)
        hours[utc_day.weekday()] = hours[6]
        profile = replace(profile, hours_by_weekday=tuple(hours))
    previous = None
    while True:
        now = clock()
        if (now.date() != utc_day or not profile.allows_anchor(now.replace(minute=0, second=0, microsecond=0))):
            emit('BTCUSD watcher stopped: outside the selected UTC session. No orders sent.')
            return None
        try:
            snapshot = read_snapshot()
            anchor = snapshot.as_of.replace(minute=0)
            if snapshot.symbol != profile.symbol or snapshot.as_of.date() != utc_day:
                raise ValueError('snapshot does not match the pinned BTCUSD session')
            setup, reason = _make_setup(anchor, {bar.time: bar for bar in snapshot.bars}, profile)
            if setup:
                reason = 'no qualifying sweep and reclaim on the latest closed candle'
                for bar in snapshot.bars:
                    signal = setup.inspect(bar, flat=True)
                    if signal:
                        if signal.time == snapshot.as_of:
                            emit(f'BTCUSD SETUP FOUND: {signal.side.upper()} at {signal.time.isoformat()} '
                                 f'· SL {signal.stop} · target {signal.target} (USD/BTC). '
                                 'Watch only; recheck freshness and preflight locally. No orders sent.')
                            return signal
                        reason = 'earlier candidate already expired'
                        break
        except ReadOnlyMarketDataError as error:
            reason = str(error)
        if reason != previous:
            emit(f'{now.isoformat(timespec="seconds")} BTCUSD# watching: {reason}')
            previous = reason
        if once:
            return None
        pause(POLL_SECONDS)


def main(argv=None):
    parser = argparse.ArgumentParser(description='Watch once per interval for a current BTCUSD# demo setup; never trade.')
    parser.add_argument('--terminal-exe', type=Path, required=True)
    parser.add_argument('--demo-login', type=int, required=True)
    parser.add_argument('--utc-date', type=date.fromisoformat, required=True)
    parser.add_argument('--broker-utc-offset-minutes', choices=(120, 180), type=int, required=True)
    parser.add_argument('--allow-weekday-on-pinned-date', action='store_true')
    parser.add_argument('--once', action='store_true', help='make one read-only check then exit')
    args = parser.parse_args(argv)
    if sys.platform != 'win32':
        parser.error('the optional MetaTrader5 bridge requires Windows')
    try:
        import MetaTrader5
        feed = MT5ReadOnly(MetaTrader5, args.terminal_exe, args.demo_login, SERVER)
        def read_snapshot():
            return feed.snapshot('BTCUSD', broker_symbol=BROKER_SYMBOL,
                                 broker_utc_offset_minutes=args.broker_utc_offset_minutes)
        watch(read_snapshot, args.utc_date, weekday=args.allow_weekday_on_pinned_date,
              once=args.once, emit=lambda line: print(line, flush=True))
    except (ValueError, ImportError, OSError) as error:
        parser.exit(2, f'BTCUSD watcher stopped: {error}. No orders sent.\n')
    except KeyboardInterrupt:
        print('BTCUSD watcher stopped. No orders sent.', flush=True)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
