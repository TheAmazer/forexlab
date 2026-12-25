# How it works

A walkthrough of `forexlab` in plain language: what goes in, what the program does with it, and what comes out. Read this after [PLAN.md](PLAN.md) if you want the *why*, or instead of it if you just want to understand the machine.

---

## The whole program in one picture

```
candles  →  hours  →  setup  →  signal  →  entry  →  exit  →  report
  (M5)      (anchors)  (zones)  (sweep+    (size by   (stop/    (JSON +
                                 reclaim)   risk)      target)   HTML)
```

Each arrow is one module. Nothing talks to the internet; nothing talks to a broker except the three commands that say so in their names.

---

## The cast of characters

The program has only a handful of nouns. Everything else is derived from these.

| Name | What it really is | Where it lives |
|---|---|---|
| `Bar` | One finished 5-minute candle: time, open, high, low, close | `signal.py` |
| `Instrument` | A symbol's settings: hours, price units, thresholds, costs | `instruments.py` |
| `Zone` | A price band remembered from the past hour, e.g. `2300.25–2301.25` | `signal.py` |
| `Setup` | One hour "armed" with up to two zones, waiting for a touch | `signal.py` |
| `Signal` | The moment the rule fires: side, stop, target, which candle | `signal.py` |
| `Event` | A line in the ledger: "at 07:05 the state became `signal`, reason `first_touch_sweep_reclaim`" | `signal.py` |
| `Position` | A trade that is open in the simulation: entry, lots, risk in USD | `replay.py` |
| `Trade` | A closed position: exit price, reason, cost, net USD, net R | `replay.py` |
| `DailyRisk` | Today's loss budget: how much is allowed, how much is spent | `risk.py` |

---

## Step 1 — Getting candles in

Three ways, all producing the same `Bar` objects:

| Command | Candles come from | Label in the report |
|---|---|---|
| `demo` | `demo.py` invents one long and one short scenario by hand | `synthetic_demo` |
| `replay PATH` | Your CSV (whether `--synthetic` or not) | `synthetic_csv` / `csv_replay` |
| `mt5-readonly` | A real demo terminal, closed bars only | `mt5_demo_readonly` |

`demo.py` is worth a look: it builds bars from a list of hand-written OHLC tuples and, for the short scenario, **mirrors** them around a fixed price (`4608 - price`). That flips a bullish pattern into a bearish one, so long and short paths are the same geometry, not two separately-typed fixtures.

Every `Bar` is validated on creation:

- the time must be UTC, on the 5-minute grid, with no seconds or microseconds;
- OHLC must be finite, positive, and consistent (`low ≤ min(open, close) ≤ max(open, close) ≤ high`).

A bad candle is never repaired. It is either an error (CSV/metadata) or counted and treated as "unavailable" (`data_quality.invalid_bars_in_input`).

---

## Step 2 — Building the hourly setup

This is the heart of the strategy. It runs once per hour boundary (`minute == 0`), and only inside the symbol's session hours.

For **gold on weekdays**, allowed anchors are UTC 07:00 through 15:00. For **Bitcoin**, Saturday 00:00–23:00 and Sunday 00:00–22:00. Nothing outside those windows is even considered.

At one anchor, `make_setup()` does this:

1. **Look back 36 candles** (three hours) from the anchor. If any is missing or invalid → skip with `invalid_or_missing_lookback`.
2. **Find the prior range**: `L` and `H` from the last 12 candles only.
3. **Reject boring or wild hours**: `H − L` must be inside the symbol's band (gold 3.00–25.00 USD).
4. **Hunt for order blocks** in the lookback. A block is a candle `B` followed by a strong candle `D` that goes the other way:
   - `B` is red and `D` is green, and `D` closes above the highs of `B` and the two candles before it → **long** candidate;
   - otherwise `B` green, `D` red, `D` closes below the three lows → **short** candidate;
   - the block's width (`B.high − B.low`) must be inside 0.30–5.00 USD for gold;
   - `D` must be a *displacement* candle: its body ≥ 1.5 × the median range of the previous ten candles;
   - no candle after `D` may poke back inside the block.
5. **Require the block to still be near the edge**: the block has to sit within 1.00 of `L` (long) or `H` (short). A block in the middle of nowhere is ignored.
6. **Require freshness**: the block must have been confirmed no more than 2 hours before the anchor.
7. **Freeze the newest eligible block per side**. Then the hour is `armed`.

If none of this is satisfied, the hour is skipped with a specific reason (`prior_range_outside_limits`, `no_fresh_near_zone`, `outside_session`, …). Skipping is the normal outcome by design — the filters are narrow, and every skip is recorded rather than silently dropped.

---

## Step 3 — Watching the hour

A frozen setup is inspected on each of the first **11** candles of the hour. For each candle, `Setup.inspect()` returns either a `Signal` or `None`, and always records why:

| Situation | Reason code |
|---|---|
| Both edges swept in one candle (`low ≤ L − 0.50` **and** `high ≥ H + 0.50`) | `both_edges_swept` — the hour is dead |
| Candle opens beyond the zone without touching it | `gap_past_zone` |
| Zone touched but its edge not swept | `edge_not_swept` |
| Swept, but the close didn't come back far enough | `reclaim_not_met` |
| Everything right, but a trade is already open | `not_flat_at_close` |
| Everything right and flat | `first_touch_sweep_reclaim` → **signal** |
| All zones used up | `zones_consumed` |
| The candle itself is missing or invalid | `missing_bar` / `invalid_bar` — the hour disarms |
| 11 candles passed | `signal_window_elapsed` |

The "reclaim" test is the part people misread, so precisely:

- **Long:** candle overlaps the zone, closes **at or above** the zone's top, its low went **at least 0.50 below `L`**, and its close is **at least 0.25 above `L`** but still **below `H`**.
- **Short:** mirror image — close at or below the zone's bottom, high at least 0.50 above `H`, close at most 0.25 below `H`, still above `L`.

A zone is **consumed on first touch**, whether or not it produces a signal. The first qualifying signal ends the hour: no second chance, no adding to a position.

Stops and targets come straight from the sweep candle:

- long: stop = sweep-low − 0.50; target = `H`
- short: stop = sweep-high + 0.50; target = `L`

---

## Step 4 — The entry decision

Signals fill on the **next candle's open**, never at the signal's close. That open is then put through a queue of vetoes, in this order:

| # | Check | If it fails |
|---|---|---|
| 1 | Is there a next candle at all? | `next_open_unavailable` |
| 2 | Any daily loss budget left? | `daily_loss_budget_exhausted` |
| 3 | Is realized equity positive? | `nonpositive_realized_equity` |
| 4 | Is the open strictly inside `[L, H]`? | `entry_outside_prior_range` |
| 5 | Is the stop distance inside 1.00–12.00 (gold)? | `stop_distance_outside_limits` |
| 6 | Is gross reward/risk ≥ 1.5? | `gross_reward_risk_below_1_5` |
| 7 | Is net planned reward/risk ≥ 1.0? | `net_planned_reward_risk_below_1` |
| 8 | Does at least 0.01 lot fit the budget? | `minimum_lot_exceeds_risk_budget` |
| 9 | Otherwise | **entered** (`next_open`) |

Every one of these decisions — including all the numbers used — is written to `risk.entry_decisions` in the report, so a skipped trade is as auditable as a taken one.

---

## Step 5 — The exit

The exit check runs on every candle while a position is open, in this exact priority:

1. **Gap through stop** → fill at the candle's open (worse than the stop).
2. **Gap through target** → fill at the target (not better).
3. **Time exit**: at or after 12 candles from entry, fill at that candle's open.
4. **Stop touched inside the candle** → fill at the stop. *If both stop and target were touched, the stop wins* — the pessimistic assumption.
5. **Target touched** → fill at the target.
6. Otherwise, keep holding.

Note the honest detail: a stop or target hit *inside* a candle is booked at that candle's close timestamp (`time + 5 min`), not at an invented intrabar second. The report's `exit_bar_open` tells you which candle it was.

Two things stop the engine from inventing an outcome:

- **Missing or invalid candle while a trade is open** → state `unresolved`, the run halts there, and the open stop risk stays *reserved*, not realized.
- **End of file with a trade still open** → also `unresolved`. The engine will not pretend it closed.
- **End of file right after a signal** → `waiting_for_next_open`. No simulated fill is invented.

---

## Step 6 — The money

Two limits apply to every entry, and the smaller one wins.

**Limit A — per-trade tier, from payoff geometry.** First compute net planned reward/risk:

```
net R:R = (distance to target − round-trip cost) / (distance to stop + round-trip cost)
```

Then look up the tier:

| Net planned R:R | Max stop risk |
|---|---|
| below 1.0 | skip |
| 1.0 – 1.5 | 0.125% |
| 1.5 – 2.0 | 0.25% |
| 2.0 – 2.5 | 0.50% |
| 2.5 – 3.0 | 0.75% |
| 3.0 + | 1.00% (the hard cap) |

**Limit B — the UTC-day loss budget.** Each UTC date starts with 2% of that day's starting realized equity. Net losing trades (booked on the exit candle's UTC date) eat into it. Wins do **not** refill it. Open stop risk is reserved before new risk is considered. When it's gone, entries stop until the next UTC day.

Lots are then rounded **down** to the 0.01 step; if even the minimum lot doesn't fit, the trade is skipped.

### A real traced example

This is actual output from `python -m forexlab demo --symbol XAUUSD` on this repo:

```
signal 07:05 UTC  long   zone 2300.25–2301.25   stop 2300.25   target 2308.00
entry  next open 2302.50
```

| Quantity | Arithmetic | Value |
|---|---|---|
| stop distance | 2302.50 − 2300.25 | 2.25 |
| + round-trip cost | + 0.40 | **all-in risk 2.65 / oz** |
| reward distance | 2308.00 − 2302.50 | 5.50 |
| net planned R:R | (5.50 − 0.40) / 2.65 | **1.9245** |
| tier | 1.5 ≤ 1.9245 < 2.0 | 0.25% |
| trade budget | 10,000 × 0.25% | $25.00 |
| daily budget | 2% of 10,000, unused | $200 available → $25 binds |
| risk per 0.01 lot | 2.65 × 100 oz × 0.01 | $2.65 |
| lots | floor(25.00 / 2.65) = 9 steps | **0.09 lots (9 oz)** |
| initial risk | 9 × 2.65 | **$23.85** |
| exit | target 2308.00 on the same candle | net $45.90 |
| net R | 45.90 / 23.85 | 1.9245 R |

Those exact values are in the report: `net_planned_reward_risk: "1.924528301886792452830188679"`, `tier_fraction: "0.0025"`, `entry_budget_usd: "25.0000"`, `lots: "0.09"`, `proposed_risk_usd: "23.8500"`.

---

## Step 7 — The report

Two artifacts, from one run:

**JSON** (`--json PATH`, or stdout) — `schema_version: 2`, and worth knowing:

- decimals are **strings** (`"23.8500"`), timestamps are UTC ISO with `Z`;
- `research_only: true` and `execution.real_orders_enabled: false` on every report;
- `risk.utc_days[]` is the day book: starting equity, limit, losses used, reserves, available, guard state;
- `risk.entry_decisions[]` is the entry audit trail: every veto and every number;
- `ledger[]` is every state change with its reason code;
- nothing identifying: no login, no server, no terminal path, no input file path — the export is built from an allowlist, and `test_cli.py` asserts the run's temp directory never appears in it.

**HTML** (`--html PATH`) — a single self-contained page, dark theme, no JavaScript, no external resources, no buttons. It shows the latest decision, the frozen or last levels, the risk day-book tables, signals, simulated trades, and the full ledger. It is safe to open offline and safe to archive.

---

## The four commands, and what each is allowed to do

| Command | Reads broker? | Can send orders? | Purpose |
|---|---|---|---|
| `demo` | no | no | Invented candles → full simulation, for demonstration and regression tests |
| `replay PATH` | no | no | Your CSV → same simulation. `--stress` doubles the modeled cost |
| `mt5-readonly` | yes, read-only | **no path exists** | Verify a demo terminal + symbol, then report the current hour's market candidate |
| `mt5-btc-demo-pilot` | yes | yes — one attempt, demo only | The supervised XM `BTCUSD#` pilot (`--check-only` never sends) |

Exit codes: `0` success, `2` refused/blocked (bad input, failed check), `3` halted/uncertain — **reconcile manually in MT5**, `130` interrupted.

---

## The broker side, layer by layer

### `mt5_readonly.py` — the eye

Verifies, in order: the executable is an absolute, existing `terminal64.exe`; the terminal connects; its reported path equals the one you named; **external Python trading is disabled** (`tradeapi_disabled is True`); account login and server match exactly; trade mode is demo; the symbol exists by its exact name (or a hard-coded, opt-in alias for XM: `GOLD.i#`, `BTCUSD#`); the clock is UTC; and the newest closed bar is *exactly* the last completed 5-minute slot — not older, not newer — with the required lookback contiguous.

If identity is verified but data is unusable, you still get a report, marked `data_unavailable` with zero signals. That distinction (connection verified ≠ data usable) is deliberate.

### `btc_watch.py` — the lookout

Polls every 10 seconds during one pinned UTC date, and alerts only when the signal's timestamp equals the newest closed candle — i.e. the setup is current, not historical. It prints a line only when the reason *changes*, and stops at session end. An alert is explicitly not an approval.

### `mt5_preflight.py` — the checklist

`preflight_demo_entry()` is one long list of refusals, built so it can be tested with no terminal. Roughly: identity and demo mode → whole account flat (unfiltered `positions_get` and `orders_get`) → inside the strategy's entry hours → an account-wide budget from a **provider** (this module never computes or reserves it) → symbol contract (market execution, SL and TP allowed, tick/volume/stop levels) → MT5 constant sanity (`TIMEFRAME_M5 == 5`, `TRADE_ACTION_DEAL == 1`, …) → current candidate → quote (bid < ask, spread ≤ max, prices on the tick grid, protection distance) → geometry on both the quoted and the worst-case entry → `order_calc_profit` for stop and target → tier and budget → `order_check`, whose echoed request must match field-for-field and whose margin must satisfy `0 < margin ≤ equity/2 ≤ free ≤ equity` and margin level ≥ 200 → then **re-check everything again** before returning.

It returns a `CheckedEntry`: a reviewed request, the quote it was checked against, risk, budget, and projected margin. It is a snapshot, not an approval.

### `demo_dispatch.py` — the one-shot memory

The rule it enforces: **an intent is attempted at most once, ever.** An intent is `(symbol, strategy family, signal candle open, action)`.

The sequence for every attempt:

1. `prepare()` → preflight, then freeze the request into canonical JSON with a **30-second** expiry.
2. `approve()` → only the exact object prepared in this session, only once, only before expiry.
3. `dispatch()`:
   - open the SQLite journal with `BEGIN IMMEDIATE`, re-run preflight inside the transaction, insert the row as `DISPATCHING`, and flip the account's one-attempt bit — all committed **before** any send;
   - optionally run a final guard (fresh quote, unchanged contract, still flat, clock moved forward);
   - send **exactly once** (the dispatcher never retries);
   - read back: historical order, deals, position, pending orders, volume, side, magic, comment, and SL/TP must all agree and be owned by this order;
   - finish as `VERIFIED` or `HALTED`.

If anything is ambiguous — timeout, partial fill, missing history, journal write failure — the account stays halted and the program tells you to reconcile by hand. A final check that blocks *after* the reservation still burns the slot, because the durable write already happened. That is intentional: burning a slot is cheap, sending twice is not.

### `mt5_btc_pilot.py` — the blend

Wires the above into one command with three mutually exclusive modes:

| Mode | Connects to MT5? | Sends? | What it does |
|---|---|---|---|
| `--provision-journal` | no | no | Creates the fixed journal in `%LOCALAPPDATA%` once, after a typed confirmation |
| `--check-only` | yes | no | Full preflight including `order_check`; prints the exact request it *would* have sent |
| `--execute-demo` | yes | once | Types a one-time challenge, then dispatches and verifies |

Plus a pin that cannot be widened from the command line: server `XMGlobal-MT5 9`, symbol `BTCUSD#`, filling `IOC`, broker offset 120 or 180, one UTC date, weekend defaults, and weekdays only with `--allow-weekday-on-pinned-date`. Costs (spread, slippage ticks, fee, reserve) are **required arguments** — no hidden defaults — because they are estimates you must own.

---

## Module map

| File | Lines | One-line job |
|---|---:|---|
| `instruments.py` | 57 | Symbol profiles: hours, units, thresholds, costs |
| `signal.py` | 173 | `Bar` validation, zone discovery, signal lifecycle |
| `risk.py` | 60 | Tier table, daily loss budget, day rollover |
| `replay.py` | 249 | The time-ordered loop: entries, exits, equity, ledger |
| `report.py` | 174 | JSON serialization + the static HTML monitor |
| `feeds.py` | 69 | Strict CSV read/write; the feed protocol |
| `demo.py` | 39 | Deterministic invented candles |
| `__main__.py` | 107 | CLI: subcommands, path checks, exit codes |
| `mt5_readonly.py` | 215 | Read-only terminal verification and bar normalization |
| `btc_watch.py` | 89 | 10-second poll for a *current* BTC setup |
| `mt5_preflight.py` | 461 | Every check an order must pass, with no connection needed |
| `demo_dispatch.py` | 438 | Sealed orders, approval, durable journal, read-back |
| `demo_entry.py` | 249 | Shared evidence helpers + stand-in-only offline entry |
| `mt5_btc_pilot.py` | 377 | The pinned XM demo pilot command |
| `__init__.py` | 3 | Version |

---

## Try it yourself

From `D:\Studies\mt5-forex-lab` in Git Bash, with the repo venv:

```bash
.venv/Scripts/python.exe -m unittest discover -q          # 139 tests
.venv/Scripts/python.exe -m forexlab demo --symbol XAUUSD --html artifacts/monitor.html --csv artifacts/xauusd-synthetic.csv
.venv/Scripts/python.exe -m forexlab replay artifacts/xauusd-synthetic.csv --synthetic --stress
```

Open `artifacts/monitor.html` in a browser. Then break something on purpose: edit a price in the CSV to `0`, or delete a row, and watch the run refuse with a reason code instead of guessing.

---

## Messages you will see, and what they mean

| Message | Meaning |
|---|---|
| `prior_range_outside_limits` | The hour was too quiet or too wild for this profile's thresholds |
| `no_fresh_near_zone` | No qualifying order block within reach of the edge |
| `edge_not_swept` | Price entered the zone but never took out the prior low/high |
| `reclaim_not_met` | Sweep happened, but the candle didn't close back the right way |
| `not_flat_at_close` | Correct setup, but a trade was already open |
| `unresolved` | Data disappeared while a trade was open; the run stops rather than assume |
| `daily_loss_budget_exhausted` | Today's 2% is spent; no more entries until the next UTC day |
| `minimum_lot_exceeds_risk_budget` | Sizing came out below 0.01 lot; the trade is skipped |
| `data_unavailable` | Terminal verified, but its candles can't be trusted right now |
| `HALTED` / exit 3 | Something may have been sent and couldn't be proven — check MT5 by hand, do not retry |
