# Documentation index

The `docs/` folder has two kinds of documents: **specifications** (the rules, written to be argued with) and **walkthroughs** (how the thing actually works, in plain language). Start with the walkthroughs if you are new.

## Read in this order

| # | Document | Answers the question |
|---|---|---|
| 1 | [BUILD.md](BUILD.md) | How was this built, what does it use, why these choices, what is missing? |
| 2 | [HOW_IT_WORKS.md](HOW_IT_WORKS.md) | What happens step by step when a run executes? |
| 3 | [GLOSSARY.md](GLOSSARY.md) | What does this word mean here? |
| 4 | [USAGE.md](USAGE.md) | How do I actually run it: commands, CSV format, exit codes, the pilot CLI? |
| 5 | [STRATEGY.md](STRATEGY.md) | What is the gold rule, exactly, with thresholds? |
| 6 | [BTCUSD_WEEKEND.md](BTCUSD_WEEKEND.md) | What changes for Bitcoin? |
| 7 | [RISK_LIMITS.md](RISK_LIMITS.md) | How much may be risked, and why those numbers? |
| 8 | [DEMO_EXECUTION.md](DEMO_EXECUTION.md) | What has to be true before an order may be sent, and what do I do by hand? |
| 9 | [PLAN.md](PLAN.md) | What are the stages, and what is still not allowed? |
| 10 | [CODEX_REVIEW.md](CODEX_REVIEW.md) | How to get a second opinion without giving anything dangerous to a model? |

Screenshots of the generated monitors and the architecture diagram live in [`images/`](images/), and [`MT5-Forex-Lab-Documentation.docx`](MT5-Forex-Lab-Documentation.docx) packages the plain-language walkthrough as a single Word document.

## Pick by role

- **Reading the code for the first time** → `BUILD.md` (the layout) then `HOW_IT_WORKS.md` (the walkthrough).
- **Sizing or risk questions** → `RISK_LIMITS.md`, then the "money" section of `HOW_IT_WORKS.md`.
- **Anything that touches a terminal** → `DEMO_EXECUTION.md` is the authority; it is written as an operator procedure, not a suggestion.
- **Explaining the project to someone else** → `HOW_IT_WORKS.md` has the one-picture flow and the traced example with real numbers.

## Three version numbers, on purpose

| Number | Meaning | Current |
|---|---|---|
| strategy version | the signal rule and its thresholds | `0.1.0` |
| risk policy version | the sizing and daily-loss rules | `0.2` |
| schema version | the JSON report format | `2` |

They move independently: the rule can stay frozen while risk policy changes, and the report format can grow a field without the strategy changing. Reports carry all three.

## What every document here is careful to say

This codebase is unusually explicit about what it has *not* proven. Those statements are deliberate and should survive edits:

- The demo data is synthetic — invented, not historical.
- No backtest has been run; no profitability is claimed anywhere.
- The pilot's real MT5 behaviour is untested against a live broker; tests use a stand-in, and a passing test is not a fill.
- Replay's risk model is per-symbol simulation, not an account-wide cap.
- Anything ambiguous halts and asks a human to reconcile.
