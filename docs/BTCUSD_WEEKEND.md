# BTCUSD weekend profile — OB–CRT BTC v0.1.0

This is a separate, unvalidated research profile for exact `BTCUSD`. The `XAUUSD` weekday schedule and signal rules stay unchanged. Reject broker aliases, other instruments, and mixed-symbol replay files. Select one exact symbol per command; do not silently choose a fallback if that feed is unavailable.

## Schedule (UTC)

- BTC anchors: Saturday 00:00–23:00 and Sunday 00:00–22:00, inclusive. No weekday BTC entries. Friday bars may supply closed lookback for Saturday's first anchors, but never trigger a BTC entry on Friday. If the broker does not publish those bars, wait for three contiguous hours of history; do not fill gaps.
- No new Sunday 23:00 setups. Because the latest Sunday entry proxy is 22:55 and the required time stop is at most 12 completed M5 bars later, a normally resolved replay exits by Sunday 23:55. Existing positions with a missing/invalid bar stay unresolved; no assumed flattening across a data outage. No changes to standing protection or time-exit price rules.
- BTCUSD can only be inspected if the operator's exact broker symbol exists and publishes fresh, valid weekend bars. Do not assume the broker's hours, symbol specifications or contract size.

## BTC research parameters

Retain the structural setup, first-touch lifecycle, UTC M5 chronology, displacement multiplier, block age, stop/target policy and minimum gross 1.5 reward/risk from the XAUUSD specification. Both profiles use [risk policy v0.2](RISK_LIMITS.md): at most 1% of current realized equity in all-in modeled stop risk, smaller lots for weaker net planned reward/risk, and a 2% UTC-day loss budget. Saturday trades can carry exposure into Sunday; losses count on the exit candle’s UTC day. Budgets are independent by replay run, not a broker-wide cap, and gaps can exceed them. The prior fixed 0.25% is a research reference only. Replace price/risk units with **USD per BTC** and use these BTC-specific starting assumptions:

| Parameter | BTCUSD research default |
| --- | ---: |
| Prior H1 range | 100–1,000 USD/BTC |
| Full-wick block width | 10–175 USD/BTC |
| Prior H1 edge distance to zone | at most 35 USD/BTC |
| Sweep distance | 15 USD/BTC |
| Reclaim cushion | 7.50 USD/BTC |
| Protective stop buffer | 15 USD/BTC |
| Entry-to-stop distance | 30–400 USD/BTC |
| Replay round-trip price cost | 15 USD/BTC; stress 30 USD/BTC |
| Illustrative replay lot model | 1 BTC/lot; 0.01 lot minimum and step (not broker metadata) |

No historical backtest results or profitability have been established. Validate separately on real weekend broker-quality BTCUSD history, with measured costs, the chronological holdout/CRT-only ablation, and forward demo. Do not pool gold and Bitcoin results for acceptance. These research commands never route orders or change their weekend schedule. The separate [supervised XM demo pilot](DEMO_EXECUTION.md#implemented-supervised-xm-btcusd-demo-pilot) has its own explicit one-date execution gates; it does not opt research or replay into weekdays.
