"""Allowlisted research facts; no broker, account or filesystem identifiers."""

import json
from dataclasses import asdict, is_dataclass
from datetime import date, datetime
from decimal import Decimal
from html import escape

from . import __version__
from .instruments import Instrument, XAUUSD, instrument
from .replay import Replay
from .risk import DAILY_LOSS_LIMIT, MAX_TRADE_RISK, ZERO

RISK_POLICY_VERSION = '0.2'

SOURCE_LABELS = {
    'synthetic_demo': 'Synthetic demo · invented prices, not historical data',
    'synthetic_csv': 'Synthetic CSV replay · invented prices, not historical data',
    'csv_replay': 'Offline CSV replay · input provenance not verified',
    'mt5_demo_readonly': 'MT5 demo · closed market data only',
}


def report_base(source, profile: Instrument = XAUUSD):
    return {'schema_version': 1, 'strategy_version': __version__, 'symbol': profile.symbol,
            'timeframe': 'M5', 'price_unit': profile.price_unit, 'source': source,
            'source_label': SOURCE_LABELS[source], 'research_only': True}


def _utc_risk_days(result):
    last_day = next(reversed(result.risk_days), None)
    for day in result.risk_days.values():
        reserved = result.risk_day_reserves.get(day.utc_date, ZERO)
        exhausted = day.remaining == ZERO
        if reserved:
            state = 'outcome_unknown' if day.utc_date == last_day and result.unresolved else 'carried_open_exposure'
        else:
            state = 'daily_loss_budget_exhausted' if exhausted else 'daily_budget_available'
        yield {'utc_date': day.utc_date, 'starting_equity_usd': day.starting_equity,
               'loss_limit_usd': day.limit, 'loss_used_usd': day.loss_used, 'open_reserved_usd': reserved,
               'available_usd': max(ZERO, day.remaining - reserved), 'loss_budget_exhausted': exhausted,
               'state': state}


def replay_report(result: Replay, source):
    state = ('unresolved' if result.unresolved else 'waiting_for_next_open' if result.pending
             else 'simulated_flat')
    decision = next((event for event in reversed(result.events)
                     if event.state in ('signal', 'skip', 'armed')), None)
    profile = result.profile
    return {**report_base(source, profile), 'schema_version': 2, 'risk_policy_version': RISK_POLICY_VERSION,
            'as_of': result.as_of,
            'execution': {'mode': 'offline_simulation', 'state': state, 'real_orders_enabled': False},
            'replay_model': {'account_currency': 'USD', f'illustrative_{profile.lot_unit}_per_lot': profile.units_per_lot,
                             'illustrative_lot_step': profile.lot_step,
                             'round_trip_price_cost': result.cost},
            'data_quality': {'invalid_bars_in_input': result.invalid_bars},
            'risk': {'scope': 'single_symbol_replay_not_account_wide', 'day_timezone': 'UTC',
                     'daily_loss_limit_fraction': DAILY_LOSS_LIMIT, 'max_trade_risk_fraction': MAX_TRADE_RISK,
                     'utc_days': list(_utc_risk_days(result)), 'entry_decisions': result.entry_risk},
            'initial_equity_usd': result.initial_equity, 'realized_equity_usd': result.equity,
            'decision': decision,
            'signals': result.signals, 'trades': result.trades, 'ledger': result.events,
            'pending': result.pending, 'unresolved': result.unresolved}


def _wire(value):
    if isinstance(value, datetime):
        return value.isoformat().replace('+00:00', 'Z')
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return format(value, 'f')
    if is_dataclass(value):
        return asdict(value)
    raise TypeError(f'not a report fact: {type(value).__name__}')


def json_text(report):
    return json.dumps(report, default=_wire, ensure_ascii=True, allow_nan=False, indent=2) + '\n'


def monitor_html(report):
    data = json.loads(json_text(report))
    profile = instrument(data['symbol'])
    decision = data['decision'] or {}
    execution = data['execution']
    risk = data.get('risk')
    signals = data['signals']
    latest = signals[-1] if signals else {}
    def safe(v):
        return escape(str(v if v is not None else '—'))

    def percent(v):
        return f'{(Decimal(v) * 100).normalize():f}%' if v is not None else None


    def table(labels, rows):
        header = ''.join(f'<th scope="col">{safe(label)}</th>' for label in labels)
        body = ''.join('<tr>' + ''.join(f'<td>{safe(item)}</td>' for item in row) + '</tr>' for row in rows)
        if not body:
            body = f'<tr><td colspan="{len(labels)}">No records</td></tr>'
        return f'<div class="scroll"><table><thead><tr>{header}</tr></thead><tbody>{body}</tbody></table></div>'

    def section(title, markup):
        return f'<section><h2>{safe(title)}</h2>{markup}</section>'

    levels = decision if decision.get('zones') else latest
    facts = [('Prior low', levels.get('low', levels.get('prior_low'))),
             ('Prior high', levels.get('high', levels.get('prior_high'))),
             ('Stop', levels.get('stop')), ('Target', levels.get('target'))]
    zones = levels.get('zones') or ({latest['side']: latest['zone']} if levels is latest and latest else {})
    for side, zone in zones.items():
        facts.append((f'{side.title()} zone', f"{zone['low']} – {zone['high']}"))
    level_markup = ''.join(f'<dt>{safe(name)}</dt><dd>{safe(value)}</dd>' for name, value in facts)
    sig_table = table(('Closed UTC', 'Side', 'Sweep close', 'Stop', 'Target'),
                      ((s['time'], s['side'], s['sweep_close'], s['stop'], s['target']) for s in reversed(signals)))
    trade_labels = ('Entry UTC', 'Side', 'Entry', 'Exit', 'Exit reason', 'Lots', 'Net USD', 'Net R')
    risk_trade_labels = ('Exit candle UTC', 'Net planned R:R', 'Tier ceiling', 'Initial stop risk USD')
    trade_table = table(trade_labels + (risk_trade_labels if risk else ()),
                        ((t['entry_time'], t['signal']['side'], t['entry'], t['exit'], t['reason'], t['lots'],
                          f"{Decimal(t['net_usd']):.2f}", f"{Decimal(t['net_r']):.3f}")
                         + ((t['exit_bar_open'], t['net_planned_reward_risk'], percent(t['tier_fraction']),
                             t['initial_risk_usd']) if risk else ())
                         for t in reversed(data['trades'])))
    risk_markup = ''
    if risk:
        days = table(('UTC day', 'Starting equity USD', 'Loss limit USD', 'Realized losses used USD',
                      'Open reserve USD', 'Available USD', 'Guard state'),
                     ((d['utc_date'], d['starting_equity_usd'], d['loss_limit_usd'], d['loss_used_usd'],
                       d['open_reserved_usd'], d['available_usd'], d['state']) for d in reversed(risk['utc_days'])))
        entries = table(('Entry bar UTC', 'Actual open', 'Net planned R:R', 'Tier ceiling', 'Daily used USD',
                         'Daily left USD', 'Entry budget USD', 'Budget limiter', 'Minimum lot risk USD',
                         'Lots', 'Proposed risk USD', 'Reason'),
                        ((e['bar_open'], e['entry_price'], e['net_planned_reward_risk'], percent(e['tier_fraction']),
                          e['daily_loss_used_usd'], e['daily_remaining_usd'], e['entry_budget_usd'],
                          e['budget_limiter'], e['minimum_lot_risk_usd'], e['lots'], e['proposed_risk_usd'],
                          e['reason']) for e in reversed(risk['entry_decisions'])))
        summary = (f"<p>{safe(percent(risk['daily_loss_limit_fraction']))} UTC daily loss budget · "
                   f"{safe(percent(risk['max_trade_risk_fraction']))} maximum modeled stop risk per trade.</p>"
                   '<p class="muted">Single-symbol simulation, not an account-wide cap. Gaps can exceed the limits. '
                   'Open stop risk is reserved at day end or replay halt; unresolved outcomes are not realized.</p>')
        risk_markup = (section(f"Risk policy {data['risk_policy_version']} · UTC day book", summary + days)
                       + section('Entry risk decisions', entries))
    ledger = table(('UTC', 'State', 'Side', 'Reason'),
                   ((e['time'], e['state'], e['side'], e['reason']) for e in reversed(data['ledger'])))
    broker_symbol = (f'<p class="muted">Broker symbol: {safe(data["broker_symbol"])}</p>'
                     if data.get('broker_symbol') else '')
    return f'''<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{safe(profile.symbol)} Monitor · MT5 Forex Lab</title>
<style>
:root {{color-scheme: dark;--bg:#111818;--panel:#192322;--line:#344540;--ink:#edf2ec;--muted:#b0c1ba;--accent:#a9e4c7;--warn:#f6c88b}}
* {{box-sizing:border-box}} body {{margin:0;background:var(--bg);color:var(--ink);font:15px/1.5 'Segoe UI',sans-serif}}
main {{max-width:72rem;margin:auto;padding:clamp(1rem,3vw,2.5rem)}} h1,h2,p,dl {{margin:0}} h1 {{font-size:clamp(1.6rem,4vw,2.5rem)}}
h2 {{font-size:1.02rem;margin-bottom:.6rem}} .muted,dt,th {{color:var(--muted)}} .tag {{color:var(--warn);font-weight:650}}
header {{display:flex;justify-content:space-between;align-items:end;flex-wrap:wrap;gap:.6rem;border-bottom:1px solid var(--line);padding-bottom:1rem}}
.overview {{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,22rem),1fr));background:var(--panel);border:1px solid var(--line);margin:.9rem 0}}
.overview>div {{padding:1rem}} .decision {{color:var(--accent);font-size:1.15rem;font-weight:650}}
dl {{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:.2rem .8rem}} dd {{margin:0}} dd,td,.mono {{font: .88rem/1.55 Consolas,monospace;overflow-wrap:anywhere}}
section {{margin:1.1rem 0}} .scroll {{overflow-x:auto;border:1px solid var(--line)}} table {{width:100%;border-collapse:collapse;text-align:left}}
th,td {{padding:.45rem .65rem;white-space:nowrap}} th {{background:var(--panel);font-weight:600}} td {{border-top:1px solid var(--line)}}
footer {{border-top:1px solid var(--line);padding-top:.9rem;color:var(--muted)}}
</style></head><body><main>
<header><div><p class="muted">MT5 Forex Lab / OB–CRT {safe(data['strategy_version'])}</p><h1>{safe(profile.symbol)} Monitor</h1><p>{safe(data['source_label'])}</p>{broker_symbol}</div>
<div><p class="tag">Execution disabled</p><p class="mono">As of {safe(data['as_of'])}</p></div></header>
<section class="overview" aria-label="Decision and levels">
<div><h2>Latest decision</h2><p class="decision">{safe(decision.get('state', 'no_decision'))}</p>
<p class="mono">{safe(decision.get('reason'))}</p><p class="muted">Execution state: {safe(execution['state'])}</p></div>
<div><h2>{'Frozen setup' if decision.get('zones') else 'Last signal levels'} · {safe(profile.short_price_unit)}</h2><dl>{level_markup}</dl></div></section>
{risk_markup}{section('Signals', sig_table)}{section('Simulated trades', trade_table)}{section('Decision ledger', ledger)}
<footer>Static report. No trade controls or broker instructions. Not evidence of profitability.</footer>
</main></body></html>
'''
