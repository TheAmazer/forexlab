# Glossary

Plain-language definitions for the words this project uses. Terms are grouped by area; each entry says what it means *here*, not in trading books generally.

---

## Candles and data

**M5** — a 5-minute candle. The only timeframe this project uses.

**Bar / candle** — one finished 5-minute period, described by four prices: open, high, low, close (OHLC). A `Bar` also carries a timestamp.

**Bar open timestamp** — the moment a candle *starts*. `07:05` means the candle covering 07:05:00–07:09:59. The project always records the start, never the end.

**Closed bar** — a candle whose period has finished. A candle still forming is never used, because its high/low/close can still change.

**UTC / UTC day** — Coordinated Universal Time. Every timestamp, session hour, and daily loss budget in this project is UTC. "UTC day" means 00:00:00–23:59:59 UTC, regardless of your local clock or the broker's clock.

**Grid** — the exact set of allowed timestamps: every 5 minutes, on the minute, no seconds. A candle at `07:03` is rejected, not moved.

**Invalid bar** — a candle that is missing, has zero/negative/non-finite prices, or has impossible OHLC (e.g. `high` below `close`). Invalid bars are counted and treated as unavailable; they are never repaired or filled forward.

**Fill forward** — copying an earlier price into a missing slot. This project never does it.

**Lookback** — the 36 candles (3 hours) before an anchor that the rule is allowed to read.

**Warmup** — extra candles before the first anchor so the very first setup has its 36-candle lookback. Friday candles may warm up Saturday's first Bitcoin anchors but can never trigger a Bitcoin entry themselves.

---

## The strategy (OB–CRT)

**OB–CRT** — "Order Block + Candle Range Theory". The name of this project's rule: a prior-hour range, an order block near its edge, then a sweep-and-reclaim of that edge.

**Anchor** — the hour boundary where a setup is built (e.g. `07:00` UTC on gold). One setup per hour, frozen at the anchor and never rebuilt mid-hour.

**Session hours** — the anchor hours a symbol is allowed to trade. Gold: weekdays 07–15 UTC. Bitcoin: Saturday 00–23, Sunday 00–22 UTC.

**Prior range (L, H)** — the low `L` and high `H` of the **last 12** candles before the anchor. Everything else is measured relative to these two numbers.

**Range filter** — the prior range must be neither too small nor too large (gold: 3.00–25.00 USD/oz) or the hour is skipped.

**Order block (zone)** — a candle `B` immediately followed by a strong opposite-direction candle `D`, remembered as the price band `[B.low, B.high]`. It represents a place where one side was absorbed.

**Displacement** — the strength test for `D`: its body must be at least 1.5× the median range of the ten candles before it. A weak `D` means no block.

**Fresh block** — a block confirmed (by `D`'s close) no more than 2 hours before the anchor, and untouched by any later candle poking back inside.

**Near edge** — a block close enough to `L` (long) or `H` (short) to matter — within 1.00 USD/oz on gold. Blocks in the middle of the range are ignored.

**Sweep** — price going past the prior low (long) or prior high (short) by at least the sweep distance (gold: 0.50). It is the "stop hunt" the rule wants to see.

**Reclaim** — after the sweep, the same candle closing back the right way: at/above the zone top (long) or at/below the zone bottom (short), and far enough inside the range (gold: 0.25 past the edge, still inside the range).

**Consumed zone** — a zone that has been touched once. It is deleted from the setup even if no signal resulted. One touch, one chance.

**Disarmed** — the hour can no longer produce a signal. Causes: both edges swept in one candle, an invalid or missing candle while flat, or the 11-candle inspection window ending.

**Signal** — the output when a touch passes every check: an anchor, a side (long/short), a stop, and a target.

**Stop / SL** — the exit price if the trade goes wrong: sweep low − 0.50 (long) or sweep high + 0.50 (short).

**Target / TP** — the exit price if it goes right: `H` (long) or `L` (short).

**Gross reward/risk** — (distance to target) ÷ (distance to stop), before costs. Must be ≥ 1.5 to enter.

**Reason code** — the short machine name attached to every skip or event, e.g. `edge_not_swept`, `daily_loss_budget_exhausted`. Reason codes are the project's audit trail.

---

## Money and risk

**R** — one unit of initial risk. If a trade risks $23.85 and makes $45.90, it made **2 R**.

**Net R** — net profit ÷ initial modeled risk, after costs. `net_r` in the report.

**Net planned reward/risk** — `(target distance − round-trip cost) / (stop distance + round-trip cost)`, computed at the actual entry price. It is payoff geometry, **not** a probability of winning.

**Tier** — the risk fraction chosen from that ratio: 0.125% down to a 1.00% hard cap. Better payoff geometry allows a larger (but capped) position.

**Round-trip cost** — the modeled price cost of entering and exiting once, expressed in price units: gold 0.40 USD/oz (0.80 stressed), Bitcoin 15 USD/BTC (30 stressed).

**Baseline vs stress** — `--stress` swaps in the higher cost, to see whether a rule survives worse assumptions.

**Daily loss budget** — 2% of the day's starting realized equity, in UTC. Net losing trades consume it; wins never refill it. When exhausted, entries stop until the next UTC day.

**Reserve** — the stop risk of a still-open position, subtracted from today's remaining budget before allowing a new entry. A reserve is not a loss.

**Lot** — the order size unit. Research model: 100 oz per lot for gold, 1 BTC per lot for Bitcoin. `0.01` is the minimum and the step. **These are illustrative, not any broker's contract specifications.**

**Floor / round down** — lots are always truncated to the 0.01 step, never rounded up. If the budget can't buy 0.01 lot, the trade is skipped.

**Equity vs balance** — equity includes open profit/loss; balance is realized. The pilot's "clean UTC day" check requires them to be equal and credit to be zero, i.e. nothing open and no bonus funds.

**Single-symbol simulation** — the replay's risk model covers one symbol in one run. It is *not* an account-wide cap, and the report says so literally (`single_symbol_replay_not_account_wide`).

---

## Broker and MetaTrader 5

**MT5 / MetaTrader 5** — the broker terminal. The project talks to it only through the official `MetaTrader5` Python wheel, only on Windows, and only when explicitly asked.

**Demo account** — a practice account. The project refuses anything that is not demo by trade mode.

**IPC** — inter-process communication: here, the local channel between Python and the running terminal. No credentials travel over it in this project.

**Read-only** — can request information, cannot place orders. `mt5-readonly` has no send code at all, and requires MT5's "external Python trading" setting to be **disabled**.

**`tradeapi_disabled`** — the MT5 terminal flag that proves external Python trading is off. The read-only command requires it to be `True`; the pilot requires it to be `False` because it must send.

**Symbol alias** — a broker's own name for an instrument (`GOLD.i#`, `BTCUSD#`). Only two aliases exist in the code, hard-coded, opt-in, and only for the server `XMGlobal-MT5 9`. Every other alias is refused.

**Market Execution** — a request type where the broker fills at its current price; no price is sent. **Instant/Request execution** — a price is sent with the order.

**IOC (Immediate Or Cancel)** — fill what you can now, cancel the rest. The pilot allows partial fills but never re-sends.

**FOK (Fill Or Kill)** — fill entirely or not at all. The default filling mode in the shared preflight.

**Filling mode mask** — the broker's advertised capability bits, which are *not* the same numbers as the request enums. The pilot requires the exact IOC-only mask `2` and request value `1`.

**Spread** — ask − bid. The pilot refuses to trade when it exceeds your stated maximum.

**Slippage** — the gap between expected and actual fill price. Budgeted in "ticks" for preflight cost estimates.

**Point vs tick** — the smallest price increment vs the actual quoting step. The pilot requires them to be consistent and everything to land on the tick grid.

**Contract size** — units per lot at the broker. Read from the terminal at preflight; never assumed.

**Stop level / freeze level** — broker minimum distances for SL/TP and for modifying orders. Checked before and after the send.

**Margin / free margin / margin level** — required collateral, unused collateral, and equity ÷ margin in percent. The preflight requires `margin ≤ equity/2 ≤ free` and margin level ≥ 200.

**Hedging vs netting** — two account models. Only retail hedging is accepted.

**`order_check`** — MT5's "dry run": validates an order and returns projected margin without sending. Its echoed request must match yours field-for-field.

**`order_send`** — actually sends. Called exactly once per attempt, by the pilot only.

**`order_calc_profit`** — MT5's own profit calculator, used so risk is measured in the account's real currency instead of by assumption.

**Retcode** — the numeric result of a send. `10009` done, `10010` partial, `10008` placed, `10006` rejected; anything else is treated as unknown.

**Read-back** — checking the broker's own records (historical order, deals, position, pending orders) after a send to prove what actually happened. A send's reply is not evidence; the read-back is.

**Manual reconciliation** — a human checking MT5 by hand after anything ambiguous. The program never retries or offset-closes for you.

---

## The order-safety layer

**Intent (intent key)** — the identity of one order attempt: `(symbol, strategy family, signal candle open in epoch seconds, action)`. Two attempts with the same intent are impossible by construction.

**Sealed order** — the exact reviewed request, frozen as canonical JSON, with a 30-second expiry. Editing a copy of it cannot change what was reviewed.

**Approval** — a local, single-use object produced by `approve()` for that one sealed order in that one session.

**Final guard** — the last-moment re-checks (fresh quote, unchanged contract, still flat, clock forward) run after the journal reservation and immediately before the send.

**Journal** — a small SQLite file recording the pin (account identity, kill latch, attempt bit) and every dispatch. One file per pinned demo account; provisioned once; never reset, replaced, or recreated.

**Pin** — the frozen identity a journal is bound to: terminal executable + data directory + login + server (+ optionally the pilot scope: date, symbol, offset).

**Kill latch** — a durable "no more sends" bit. It blocks new attempts; it cannot undo one already admitted.

**Attempt cap** — the journal allows a total of one attempt. `attempted` flips 0 → 1 under `BEGIN IMMEDIATE` and never back.

**`DISPATCHING` / `VERIFIED` / `HALTED`** — the three durable states. `DISPATCHING` is committed before the send; `VERIFIED` means read-back proved the position; `HALTED` means it could not be proven.

**`DispatchBlocked`** — "nothing was sent." **`DispatchUncertain`** — "something may have been sent and could not be recorded." The second one always means: check MT5 by hand, do not retry.

**Provision** — the one-time creation of the fixed journal, with its own `.provisioned` marker file, after a typed local confirmation.

**LocalAppData** — `%LOCALAPPDATA%` on Windows. Where the pilot's journal must live; never a command-line path, the repo, or a temp folder.

**TTY challenge** — the confirmation step: the program prints `Type exactly: CONFIRM <random>` and you must type it exactly, at a real terminal, within the time limit.

---

## Reports and validation

**Sanitized export** — the JSON report. It contains market decisions but no login, server, terminal path, or input path — and tests assert that.

**Ledger** — the ordered list of every state change with its reason code.

**`unresolved`** — a trade still open when data ended or went missing. Its risk stays reserved; its outcome is unknown.

**`pending` / `waiting_for_next_open`** — a signal fired but the next candle didn't exist yet. No fill is invented.

**Schema version / strategy version / risk policy version** — three separate version numbers, because the output format, the rule, and the money rules change independently.

**Holdout** — data you look at exactly once, at the end, to test a frozen rule. Gold: build on 2018–2021, validate on 2022–2023, hold out 2024–2025. **Proposed but not yet run in this project.**

**Ablation** — removing one component (here: the order-block filter) and re-running, to see whether it actually added anything.

**Profit factor / expectancy / drawdown** — total wins ÷ total losses; average result per trade; the deepest peak-to-trough equity fall. Proposed acceptance metrics, not measured results.

**Paired block bootstrap** — a statistical test of whether a rule beats its own baseline week after week, rather than by luck. Proposed, not run.
