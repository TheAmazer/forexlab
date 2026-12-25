# MT5 Forex Lab · XAUUSD and BTCUSD

> Working reference for this repository — commands, CSV rules, exit codes and the demo pilot CLI. New here? Start with the [front page](../README.md), [how it was built](BUILD.md) and [how it works](HOW_IT_WORKS.md); unfamiliar words are in the [glossary](GLOSSARY.md).

Stage 1 is a local M5 research monitor and simulator. Its offline commands use one exact, case-sensitive symbol: **`XAUUSD`** (default) or **`BTCUSD`** (pass `--symbol BTCUSD`). They have no aliases, fallback symbols, shared equity/risk, or broker order access. Synthetic results are invented, not historical evidence or investment advice. See the [weekday XAUUSD strategy](STRATEGY.md), [weekend BTCUSD profile](BTCUSD_WEEKEND.md), [risk policy](RISK_LIMITS.md), and [validation plan](PLAN.md).

**New to the code?** Start with [how it was built](BUILD.md) and [how it works](HOW_IT_WORKS.md), and use the [glossary](GLOSSARY.md) for unfamiliar terms. [All docs](../README.md).

## Run offline

From the repo root in Git Bash, with Python 3.10+ (no packages to install):

```bash
python -m unittest discover -v
mkdir -p artifacts
python -m forexlab demo --symbol XAUUSD --html artifacts/monitor.html --csv artifacts/xauusd-synthetic.csv --json artifacts/decision.json
python -m forexlab replay artifacts/xauusd-synthetic.csv --synthetic --json artifacts/replay-decision.json
python -m forexlab replay artifacts/xauusd-synthetic.csv --synthetic --stress --json artifacts/stress-decision.json

python -m forexlab demo --symbol BTCUSD --html artifacts/btcusd-weekend.html --csv artifacts/btcusd-synthetic.csv --json artifacts/btcusd-weekend-decision.json
python -m forexlab replay artifacts/btcusd-synthetic.csv --symbol BTCUSD --synthetic --json artifacts/btcusd-weekend-replay.json
python -m forexlab replay artifacts/btcusd-synthetic.csv --symbol BTCUSD --synthetic --stress --json artifacts/btcusd-weekend-stress.json
```

Open `artifacts/monitor.html` (gold) or `artifacts/btcusd-weekend.html` (Bitcoin) directly in your browser. Both are static and have no network dependencies or trade controls. The `demo` command generates deterministic invented long and short scenarios. Use `replay PATH` on your own dataset; omit `--synthetic` for data not known to be invented. `--equity` sets illustrative USD starting equity (default `10000`). Round-trip cost is `0.40` USD/oz for gold and `15` USD/BTC for Bitcoin; `--stress` raises it to `0.80` USD/oz or `30` USD/BTC, respectively. Commands output JSON on stdout unless `--json PATH` is set. Create output parent directories first.

BTCUSD setup hours (UTC) are Saturday 00:00–23:00 and Sunday 00:00–22:00 inclusive. Friday candles may supply warmup but cannot trigger entries. The latest possible Sunday entry is 22:55; a normally resolved trade exits by 23:55. If required bars are missing or invalid, the replay does not assume a fill.

### CSV input

Exact header and example (UTF-8; an input BOM is accepted):

```csv
symbol,time,open,high,low,close
XAUUSD,2025-01-06T07:00:00Z,2303.25,2304.25,2300.75,2302.25
```

Each row is an already **closed** M5 candle, stamped with its **UTC bar open** (`Z` or `+00:00`) on the five-minute grid. Every row must match the selected exact symbol; mixed-symbol files, mismatches, duplicate or out-of-order times, and malformed rows/timestamps are errors. Prices are USD per troy ounce for XAUUSD and USD per BTC for BTCUSD. Invalid OHLC on a structurally valid row is counted and treated as unavailable, not repaired. Missing candles are never filled forward. Include 36 uninterrupted pre-anchor bars for a setup. An outage affecting an open trade halts replay as unresolved; reported equity is realized only. End-of-file before the next open means pending (no simulated fill); an open position at EOF is unresolved, not liquidated artificially.

Replay enters on the next M5 open if its price and rounded risk qualify. Protective orders apply on the entry bar, stop wins ambiguous same-bar touches, gaps through stop use the adverse open, and target gaps are booked at the target. A 12-completed-bar time exit uses the following open, with standing stops and targets taking precedence there. The illustrative USD model uses 100 oz/lot for XAUUSD or 1 BTC/lot for BTCUSD, with a 0.01 lot minimum and step. These are not MT5 contract specifications. Decimal JSON prices, amounts and ratios are strings to avoid binary rounding; timestamps are UTC ISO 8601. `exit_bar_open` identifies the candle, not an invented intrabar fill time.

[Risk policy v0.2](RISK_LIMITS.md) keeps the 1.5 minimum gross reward/risk and uses net planned reward/risk at the actual open to choose a tier: weaker setups get smaller lots, below 1.0 net is skipped, and the maximum modeled stop risk including costs is 1% of current realized equity. The 2% UTC-day budget is anchored to starting daily realized equity, consumed by net losing trades on their exit candle’s UTC day, and never refilled by wins. Replay sizes to the smaller remaining budget, rounds lots down, and skips if the minimum lot does not fit. Gaps can exceed either limit; exhausted budgets block further entries until the next UTC day. The previous fixed 0.25% sizing is a historical research reference, not the current rule or proof of performance.

## Optional MT5 read-only demo

Sign into the expected dedicated Windows demo in MT5 first. In **Options → Experts** (or **Expert Advisors**), check **Disable algorithmic trading via external Python API** and save with **OK**. The global Algo Trading switch is a separate setting. The app checks the terminal's active settings, not an unsaved dialog. Use 64-bit Windows Python; optional install in your project venv: `python -m pip install --only-binary=:all: MetaTrader5==5.0.6231`. Offline use needs no package.

```bash
python -m forexlab mt5-readonly --confirm-read-only --terminal-exe 'C:/Path/To/DedicatedDemo/terminal64.exe' --demo-login EXPECTED_DEMO_LOGIN --server 'ExactDemoServer' --symbol XAUUSD --json artifacts/demo-readonly.json
```

Replace the placeholders locally. For `XMGlobal-MT5 9`, opt in to the verified symbol names for read-only use: `--symbol XAUUSD --broker-symbol 'GOLD.i#'` or `--symbol BTCUSD --broker-symbol 'BTCUSD#'`. These are broker quote aliases, not new strategy instruments or approved trading symbols. Without explicit opt-in the adapter still requires the exact canonical name; every other alias is rejected. Do not provide a password to this app. The MT5 API may start the specified terminal if not running, so start and verify the dedicated demo manually before authorizing use. The adapter does not log in or switch accounts; it matches terminal installation, login, exact server and demo trade mode before requesting market data. After identity and symbol verification it writes a monitor even if the fresh closed data is unusable. In that case **data unavailable** means a verified connection, zero signals, and no assumed timestamp correction. When data is valid, the app scans the current UTC hour for a **market candidate conditional on flat** only during the selected profile’s setup hours, without inspecting broker positions, placing orders, or using replay sizing against a broker.

For XM's broker-time feed, explicitly pass `--broker-utc-offset-minutes 120` in its winter time or `180` in its summer time. The app checks the offset against a fresh tick from the selected symbol before using the resulting UTC candles. If it rejects the clock, synchronize Windows under **Settings → Time & language → Date & time → Sync now**; do not loosen the freshness check. This option affects read-only analysis only.

### Watch for the first setup without enabling trading

Run `python -m forexlab.btc_watch --terminal-exe 'C:/PATH/TO/terminal64.exe' --demo-login DEMO_LOGIN --utc-date YYYY-MM-DD --broker-utc-offset-minutes 120` with the demo terminal open and external Python trading **disabled**. Use `180` only when that is the verified broker offset. Add `--allow-weekday-on-pinned-date` only for an explicitly authorized date; it does not change the weekend profile. The watcher polls every 10 seconds, checks only the current closed M5 signal on the pinned demo, and exits with an alert on the first setup or when the session ends. `--once` runs a single check. Stale or misaligned data produces no alert. Ctrl+C stops a local run. The alert is not an approval or order: recheck freshness with the supervised preflight separately.

## Sanitized review export

```bash
mkdir -p artifacts
python -m forexlab demo --json artifacts/decision.json
# Or local input: python -m forexlab replay path/to/bars.csv --json artifacts/decision.json
```

The JSON contains typed decision facts, reason codes, zones and stops/targets; it omits credentials, login/server, terminal identity and source paths. Offline replay exports (schema 2) and monitors show the risk policy version separately from the signal strategy, with entries’ net planned reward/risk, tier, rounded modeled stop risk, and the UTC day book’s limits, realized losses, reserves and guard states. The day book retains sizing/exposure days and the last processed day, not a row for each empty date in a gap. An unresolved trade’s stop risk remains reserved, not realized; the MT5 read-only export does not apply this replay sizing. This is a research ledger, not an execution journal. Inspect the supplied export before sharing; price data can still be proprietary.

For optional Codex review, copy only reviewed, sanitized inputs to a separate OS identity or VM and verify that it has no access to broker IPC, credentials, terminal files, execution journals, or order/arm controls. A prompt or workspace directory is not isolation. Check the installed CLI and its read-only sandbox, then ask it to explain decision evidence from that copy only. Never consume the review as an approval. If any prerequisite is absent or unverifiable, skip the review rather than falling back. See [the read-only Codex review workflow](CODEX_REVIEW.md) for a sample invocation. Codex CLI review integration was not exercised.

## Supervised XM BTCUSD# demo pilot

The separate `mt5-btc-demo-pilot` command supports one locally approved **demo** Market Execution/IOC entry for `BTCUSD#` on `XMGlobal-MT5 9`, one exact login and UTC date, and one fixed journal attempt. Saturday/Sunday defaults are unchanged; a weekday needs a separate explicit opt-in on the pinned date. Use `--check-only` first. Follow the [operator procedure](DEMO_EXECUTION.md#operator-procedure-dedicated-windows-demo-in-person) for clock, terminal, risk and manual reconciliation; `mt5-readonly` never sends or grants authority to trade. The pilot's complete CLI workflow is tested against a stand-in. No actual broker entry or close, worker, live/contest route, rolling broker loss ledger or profitability has been verified or enabled by these tests.
