# How this project was built

A plain-language account of how the **`forexlab`** project (`D:\Studies\mt5-forex-lab`) was put together: what tools it uses, why those choices were made, and what was deliberately left out.

Everything below is taken from the code and the planning docs in this repo. Where something was not verified, it says so plainly, because the project itself is strict about that distinction.

---

## 1. What was built, in one paragraph

A local Windows Python program that studies one specific trading idea on gold (`XAUUSD`) and Bitcoin (`BTCUSD`) using 5-minute candles. It can (a) invent a small set of test candles and replay them, (b) replay a CSV of candles you supply, (c) look at a real MetaTrader 5 demo terminal read-only, and (d) place **one** supervised demo order on one pinned account, one UTC date, one attempt — only if every check passes. It cannot trade a live account. It has no web server, no database server, no cloud calls, and no packages to install for the offline parts.

**Size today (measured):** 15 source modules, ~2,760 lines; 13 test files, ~2,564 lines; 139 tests, all passing.

---

## 2. The build order

`docs/PLAN.md` is the plan the project was built against, and the module layout plus test names follow it closely. Followed in that order, the build looks like this:

| Step | What was added | Why it came first |
|---|---|---|
| 1 | Reading candles: `signal.Bar`, `feeds.read_csv` | Nothing else can be trusted until one candle is validated exactly |
| 2 | Instruments: `instruments.Instrument` | Price units, hours, and thresholds belong to a symbol, not to the strategy code |
| 3 | The rule: `signal.make_setup`, `Setup.inspect` | Pure function of candles in, signal out — no account, no broker |
| 4 | Measuring money: `risk.DailyRisk`, `risk_fraction` | Sizing must be separate from signal detection so each can be tested alone |
| 5 | Replay: `replay.replay` | Runs the rule over many hours, in time order, and records every decision |
| 6 | Output: `report.replay_report`, `monitor_html` | Static JSON + a static HTML page, generated from real output, never hardcoded |
| 7 | A command line: `__main__.py` | `python -m forexlab demo` / `replay` as one stable interface |
| 8 | Optional broker eye: `mt5_readonly.py` | Read-only connection added only after the offline engine was finished and tested |
| 9 | An alert loop: `btc_watch.py` | Polls for a setup; still never trades |
| 10 | Order safety: `mt5_preflight.py` | All the checks an order would need, testable with no connection |
| 11 | One-shot memory: `demo_dispatch.py` | Durable journal so an order can never be sent twice, even after a crash |
| 12 | The pilot: `demo_entry.py`, `mt5_btc_pilot.py` | Assemble 10 + 11 into one supervised demo command |

The pattern throughout: **build the boring, testable part first; add the irreversible part last, and only behind explicit flags.**

---

## 3. What it uses (and what it refuses to use)

### Python 3.10, standard library only

This is the single biggest decision in the project. Verified: across all 15 modules and all 13 test files, every import is from the standard library (`argparse`, `csv`, `dataclasses`, `datetime`, `decimal`, `enum`, `html`, `json`, `pathlib`, `re`, `secrets`, `sqlite3`, `statistics`, `threading`, `unittest`, …). No `requests`, no `pandas`, no `pytest`, no `numpy` — not one line of `forexlab/` or `tests/` imports any of them.

Why it matters:

- Anyone can run the research part with a stock Python and nothing else — no environment to break.
- Nothing can silently change behaviour between machines.
- Reviewers can read every line that touches money.

The only third-party code that exists here at all is the official `MetaTrader5` wheel (`5.0.6231`), and it is imported **inside** two functions, only on Windows, only by the terminal commands. This repo's `.venv` happens to have it installed (along with `numpy 2.2.6`, which the wheel pulls in), but no module imports it at load time and the test suite never imports it — which is why all 139 tests run on a machine with no broker terminal at all.

### `Decimal`, not `float`

Every price, lot, and amount is a `Decimal`. Floats would let `0.1 + 0.2` style errors creep into stop distances and risk budgets. In the JSON reports, decimals are written as **strings** on purpose, so a consumer cannot re-introduce binary rounding.

### Frozen dataclasses as the vocabulary

`Bar`, `Zone`, `Signal`, `Position`, `Trade`, `CheckedEntry`, `SealedOrder` are `@dataclass(frozen=True)`. They are facts, not containers to fiddle with. The few mutable objects (`Setup`, `Replay`, `DailyRisk`) are exactly the things that must change as time moves.

### Files and a local SQLite file, nothing more

The only state that survives a run is:

- `artifacts/*.json` and `*.html` — outputs you ask for explicitly;
- one SQLite journal in `%LOCALAPPDATA%\ForexLab-XM-BTC-Pilot-v1\`, created once by an explicit `--provision-journal` command.

No config file, no environment variables, no credentials file, no account switch.

### `argparse` subcommands as the whole UI

`python -m forexlab {demo,replay,mt5-readonly,mt5-btc-demo-pilot}`. There is no GUI and no server. The HTML monitor is a static, self-contained page with no JavaScript and no network calls — a report you can open, mail, or archive.

### `unittest`, with fake terminals instead of connections

Not `pytest`. Why: it ships with Python, so the test suite needs zero installs. And the broker tests do not connect to MetaTrader at all — they pass in a hand-written fake object that pretends to be the MT5 API (see `tests/test_mt5_preflight.py` `BrokerDouble`, `tests/test_mt5_btc_pilot.py` `XMStandIn`).

---

## 4. The four habits you will see in every file

### Habit 1 — Inject the dangerous thing

Modules never do `import MetaTrader5` at the top. The terminal API arrives as a parameter named `api`:

```python
def preflight_demo_entry(api, *, expected, symbol, budget_for, policy, clock=...):
```

That one decision is why 139 tests run on any laptop without ever touching a broker terminal — and why "does it behave when the broker returns nonsense?" is an ordinary unit test instead of a manual experiment.

### Habit 2 — Fail closed; refuse rather than guess

The code is deliberately annoying when input is ambiguous:

- a CSV row for `XAUUSD.a` is an error, not an alias for `XAUUSD`;
- a missing 5-minute candle is never filled forward;
- a stale MT5 bar is rejected, not shifted into place;
- `type(value) is int` is used instead of "is roughly a number", so `True` is not a valid login;
- an unknown order outcome halts the account instead of retrying.

Every skip is written down as a **reason code** (`edge_not_swept`, `daily_loss_budget_exhausted`, `next_open_unavailable`, …) so a refusal is explainable later.

### Habit 3 — Separate "what the market did" from "what we would do about it"

Three clean layers, each importable on its own:

1. **Market facts** — `Bar`, `Zone`, `Signal` (`signal.py`). Knows nothing about money.
2. **Research accounting** — `DailyRisk`, `replay.py`. Knows nothing about a broker.
3. **Broker reality** — `mt5_readonly.py`, `mt5_preflight.py`, `demo_dispatch.py`, `mt5_btc_pilot.py`. Knows nothing about how the strategy was chosen.

Crossing those boundaries is what usually turns a research toy into a money-losing machine, so the imports run strictly downward.

### Habit 4 — State the limits out loud

The project keeps saying what it *cannot* do, in the code and in the docs: `real_orders_enabled: False`, `research_only: True`, "Execution disabled" printed in the HTML header, `mt5-readonly` has no send path at all, the watcher's alerts say "No orders sent."

---

## 5. How the code was validated

`python -m unittest discover -q` → **139 tests, OK** (verified locally, ~14 s).

The tests are not samples; they are the specification. A few representative ones, so you know what kind of guarantee you have:

| Test behaviour | What it proves |
|---|---|
| Run the CLI in a subprocess and parse stdout (`test_cli.py`) | The real command works end to end, not just imported functions |
| Assert the exported JSON does **not** contain the temp directory path | The "sanitized export" claim is enforced, not promised |
| Assert `'<button' not in` the HTML | The monitor really has no trade controls |
| `--stress` run must produce a *lower* net than baseline | Costs actually flow into results |
| Feed the fake terminal `None`, `[]`, `False` for history and expect a block | Ambiguous broker data fails closed |
| Patch `sys.stdin`/`sys.stdout` to simulate a person typing the 30-second challenge | The local approval path is exercised, including a wrong answer |
| Re-enter the same intent after a simulated crash | "Never dispatch an intent twice" is durable, not in-memory |

Tests never import the MT5 wheel. All broker data in tests is invented, and several test files state that on their first line.

---

## 6. What was intentionally left unbuilt

Being explicit about the gaps is part of the design:

- **No live trading path.** Not disabled by a flag — there is no code for it.
- **No historical backtest results.** The validation protocol in `docs/STRATEGY.md` (2018–2021 build, 2022–2023 validate, 2024–2025 holdout) is written but not run. No performance claim exists anywhere.
- **No automated worker.** No scheduler, no auto-arm, no automatic close, no re-arm after a trade.
- **No account-wide risk ledger for real.** Replay's 2% daily budget is per single-symbol simulation run; the docs say so in the output itself (`single_symbol_replay_not_account_wide`).
- **Real MT5 behaviour unverified.** The pilot's contract expectations for `XMGlobal-MT5 9`, real `order_check`, IOC fills, history latency, and manual close have not been observed on a real terminal by this build. The tests use a stand-in; the docs call a passing test "not an XM fill".
- **Codex review workflow unexercised.** Described in `docs/CODEX_REVIEW.md`, marked as not run.
- **No public development chronology.** The project is published as a single initial commit, so git history does not show how it grew; `docs/PLAN.md` and `docs/BUILD.md` carry that story instead.

---

## 7. Repository map

```
mt5-forex-lab/
├── README.md              The front page: what it is, screenshots, quickstart, status
├── docs/
│   ├── USAGE.md           The working reference: commands, CSV format, pilot CLI
│   ├── MT5-Forex-Lab-Documentation.docx  Every layer in one Word document
│   ├── images/            Screenshots of the generated monitors + the architecture diagram
│   ├── STRATEGY.md        The gold rule, precisely (signal spec, replay spec, validation plan)
│   ├── BTCUSD_WEEKEND.md  The Bitcoin profile: weekend hours + BTC-scale thresholds
│   ├── RISK_LIMITS.md     Risk policy v0.2: tier table, 1% per trade, 2% per UTC day
│   ├── DEMO_EXECUTION.md  The demo-order staging gates + operator procedure
│   ├── PLAN.md            Stage plan (Stage 1 → 4), API references
│   ├── CODEX_REVIEW.md    Optional advisory review workflow
│   ├── BUILD.md           ← this file
│   ├── HOW_IT_WORKS.md    The walkthrough: data in, decisions out
│   └── GLOSSARY.md        Plain-language terms
├── forexlab/              The program (15 modules)
├── tests/                 The specification (13 files, 139 tests)
├── artifacts/             Generated outputs (git-ignored), e.g. monitor.html
└── .venv/                 Python 3.10.4 venv: metatrader5 5.0.6231 + numpy 2.2.6 (its dependency), nothing else
```

The `artifacts/` folder you see is example output from earlier runs: gold and BTC monitors, synthetic CSVs, decision JSONs, stress runs. They are generated files, safe to delete and regenerate with the commands in the README.

---

## 8. If you want to change something, the safe order is

1. Change the rule → `signal.py` and update `docs/STRATEGY.md` together.
2. Change money behaviour → `risk.py` / `replay.py` and `docs/RISK_LIMITS.md` together.
3. Change output → `report.py` (and fix `test_cli.py`, which asserts the shape).
4. Change a broker check → `mt5_preflight.py` first, `_run_attached` last, and keep the tests' fake API in sync.
5. Run `python -m unittest discover -q` before and after. Everything in this project is graded by that suite.
