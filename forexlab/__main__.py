"""Command-line entry point for research and the supervised XM demo pilot."""

import argparse
import csv
from decimal import DecimalException
from pathlib import Path
import sys

from .demo import demo_bars
from .feeds import read_csv, write_csv
from .instruments import PROFILES, SYMBOL, instrument
from .mt5_btc_pilot import configure_parser as configure_btc_pilot
from .replay import replay
from .report import json_text, monitor_html, replay_report


def _output_paths(parser, args):
    copy = getattr(args, 'csv', None)
    source = getattr(args, 'input', None)
    paths = [p.resolve() for p in (copy, source, args.html, args.json) if p is not None]
    if len(paths) != len(set(paths)):
        parser.error('input and output paths must all be distinct')


def main(argv=None):
    parser = argparse.ArgumentParser(prog='python -m forexlab', description='XAUUSD and BTCUSD M5 research monitor')
    sub = parser.add_subparsers(dest='mode', required=True)
    synthetic = sub.add_parser('demo', help='run invented scenarios for one symbol offline')
    synthetic.add_argument('--csv', type=Path, help='write the deterministic synthetic bars')
    offline = sub.add_parser('replay', help='replay closed single-symbol candles from CSV')
    offline.add_argument('input', type=Path)
    offline.add_argument('--synthetic', action='store_true', help='label input as invented data')
    broker = sub.add_parser('mt5-readonly', help='inspect an authorized dedicated demo terminal',
                            allow_abbrev=False)
    broker.add_argument('--terminal-exe', required=True, type=Path)
    broker.add_argument('--demo-login', required=True, type=int, help='expected existing demo login')
    broker.add_argument('--server', required=True, help='exact expected demo server')
    broker.add_argument('--confirm-read-only', action='store_true', help='authorize read-only demo connection')
    broker.add_argument('--broker-symbol', help='explicit allowlisted read-only broker symbol for the selected strategy symbol')
    broker.add_argument('--broker-utc-offset-minutes', type=int, choices=(120, 180),
                        help='explicit XM demo server offset; verified against a fresh tick before use')
    configure_btc_pilot(sub.add_parser('mt5-btc-demo-pilot', allow_abbrev=False,
                                      help='locally supervise one pinned XM BTCUSD# demo attempt'))
    for command in (synthetic, offline):
        command.add_argument('--stress', action='store_true', help='use the higher modeled cost for the selected symbol')
        command.add_argument('--equity', default='10000', help='illustrative starting USD equity')
    for command in (synthetic, offline, broker):
        command.add_argument('--symbol', default=SYMBOL, choices=tuple(PROFILES),
                             help=f'exact symbol for this run (default: {SYMBOL})')
        command.add_argument('--html', type=Path, help='write the static monitor')
        command.add_argument('--json', type=Path, help='write sanitized decision JSON instead of stdout')
    args = parser.parse_args(argv)
    if args.mode == 'mt5-readonly' and not args.confirm_read_only:
        parser.error('mt5-readonly requires --confirm-read-only on an authorized dedicated demo terminal')
    if args.mode == 'mt5-btc-demo-pilot':
        from .demo_dispatch import DispatchUncertain
        from .mt5_btc_pilot import run_command

        try:
            return run_command(args)
        except (OSError, ValueError, DecimalException) as exc:
            parser.exit(2, f'forexlab: {exc}\n')
        except DispatchUncertain as exc:
            parser.exit(3, f'forexlab: {exc}; reconcile manually in MT5\n')
        except KeyboardInterrupt:
            parser.exit(130, 'forexlab: interrupted; if dispatch started, reconcile in MT5 and do not retry\n')
    _output_paths(parser, args)
    try:
        if args.mode == 'mt5-readonly':
            if sys.platform != 'win32':
                raise ValueError('the optional MetaTrader5 bridge requires Windows')
            try:
                import MetaTrader5 as api
            except (ImportError, OSError):
                raise ValueError('optional MetaTrader5 Windows wheel unavailable; see README.md') from None
            from .mt5_readonly import MT5ReadOnly

            feed = MT5ReadOnly(api, args.terminal_exe, args.demo_login, args.server)
            report = feed.inspect(args.symbol, broker_symbol=args.broker_symbol,
                                  broker_utc_offset_minutes=args.broker_utc_offset_minutes)
        else:
            if args.mode == 'demo':
                bars = demo_bars(symbol=args.symbol)
                source = 'synthetic_demo'
            else:
                bars = read_csv(args.input, symbol=args.symbol)
                source = 'synthetic_csv' if args.synthetic else 'csv_replay'
            profile = instrument(args.symbol)
            result = replay(bars, equity=args.equity, symbol=args.symbol,
                            cost=profile.stress_cost if args.stress else profile.baseline_cost)
            report = replay_report(result, source)
            if args.mode == 'demo' and args.csv:
                write_csv(args.csv, bars, symbol=args.symbol)
        if args.html:
            args.html.write_text(monitor_html(report), encoding='utf-8')
        text = json_text(report)
        if args.json:
            args.json.write_text(text, encoding='utf-8')
        else:
            sys.stdout.write(text)
    except (OSError, ValueError, DecimalException, csv.Error) as exc:
        parser.exit(2, f'forexlab: {exc}\n')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
