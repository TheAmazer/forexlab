# Risk policy v0.2 — hard sizing limits for both profiles

This replaces fixed risk sizing for new simulations. The signal, validity of the order block, stops, targets, and instrument schedules do not change. The old fixed 0.25% baseline and new variable sizing are different test versions. The caps are limits on sizing and on further entries, **not guarantees of realized loss** through gaps, worse fills, slippage or disconnections. No broker execution is enabled.

## Before an entry

1. Keep the instrument's existing stop-distance bounds and minimum 1.5:1 **gross** reward/risk. Use the actual replay entry (not the signal close). Compute estimated **net planned** reward/risk as `(target distance - round-trip price cost) / (stop distance + round-trip price cost)`. This is payoff geometry, not a win-probability estimate. Historical probability is unknown; do not assign probabilities or let Codex change risk.
2. Size at most the following fractions of current positive equity, always capped at 1%:

| Net planned reward/risk | Maximum modeled stop risk |
|---|---:|
| Below 1.0 | Skip |
| 1.0 to below 1.5 | 0.125% |
| 1.5 to below 2.0 | 0.25% |
| 2.0 to below 2.5 | 0.50% |
| 2.5 to below 3.0 | 0.75% |
| 3.0 or more | 1.00% |

3. Start each UTC calendar day with a loss budget of **2% of starting daily equity**. In replay, starting equity means carried realized equity before processing the first M5 slot of the day; intrabar exits belong to the UTC date of their candle open. Add the magnitude of each closed net losing trade to the day's used budget; winning trades don't refill it. Subtract reserved stop risk of any open exposure before considering new risk. Single-position replay cannot add while already exposed. Suppress new entries once the budget is consumed; reset only when the next UTC day starts. An unfillable or unresolved position is not an assumed flattening or reset.
4. Final entry budget is the **lower** of the applicable trade tier and the remaining daily budget. Use all-in stop risk in account USD, round the instrument's lots down, and skip if the minimum lot does not fit. Tighten the money at risk by using fewer lots, not by moving the stop inside the setup. Record the selected tier/net R:R, proposed risk and daily gate outcomes in research output.

## Required before broker order execution

Use one **account-wide**, durable ledger shared by XAUUSD, BTCUSD and any account exposure; independent replay runs remain single-symbol simulations and do not constitute a shared broker cap. Broker-side sizing must use true account currency, contract and tick/volume metadata, fees and conservative entry/stop slippage. Reserve exposure durably before sending and reconcile broker positions and deals, preserving the day's anchor, accumulated losing deals, and halt across restarts. Block new sends if daily data, open exposure, or a known good start-of-day equity is unavailable; additionally halt for account equity drawdown of 2% from the daily anchor including open P/L. At UTC rollover, reconcile carried exposure, do not assume it disappeared. Broker positions remain protected; do not remove protection when blocking new entries. Never infer win probability from R:R; future probability-based changes require out-of-sample calibration and separate validation.
