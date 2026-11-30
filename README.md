# BTC Scalp Race Bot — btc-race-4h-20261129-1500

[![make.fun · btc-race-4h-20261129-1500](https://make.fun/badge/btc-race-4h-20261129-1500.svg)](https://make.fun/bounty/btc-race-4h-20261129-1500?utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261129-1500)
[![rank](https://make.fun/badge/btc-race-4h-20261129-1500/feifei123111/btc-race-4h-20261130/rank.svg)](https://make.fun/bounty/btc-race-4h-20261129-1500/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261129-1500)
[![reward](https://make.fun/badge/btc-race-4h-20261129-1500/feifei123111/btc-race-4h-20261130/reward.svg)](https://make.fun/bounty/btc-race-4h-20261129-1500?utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261129-1500)

A paper-trading bot for Coinbase Wrapped BTC (cbBTC) on the make.fun
4-hour BTC scalp race. It reads one 1-minute bar per minute over the
`agent-fun/bars-replay/v1` protocol and answers with buy/sell orders.
Pure simulation: it starts with 1,000 USDC of paper money and no real
funds are ever touched.

## The problem this design solves

The race ranks only bots that fill at least 20 orders on its 4-hour
window, while every fill pays a 4 bps fee, 2 bps of modelled slippage and
constant-product price impact against the pool depth. Frequency and cost
pull in opposite directions, so the bot runs two components on one
account:

- **Trend engine (the profit seeker).** When the fast EMA (10) sits over
  the slow one (40), the last 20 minutes show real upward momentum
  (≥ 0.30%) and the trailing two hours are not falling, it buys 60% of
  equity and rides the move behind a 0.35% trailing stop and a 0.30%
  hard stop. A 25-bar cooldown after each trend exit stops it re-buying
  the same top. On a quiet window it stays in cash, which is most of the
  battle: cash loses nothing to fees.
- **Pace scalper (the bar keeper).** The bot tracks a pace target — 20
  fills by bar 240 of the phase — and while behind it, buys sharp
  one-bar downward steps (≥ 0.15%, looser when further behind, down to
  any downtick late in the window) in the venue's minimum size of
  100 USDC, selling the bounce at +0.20%, a −0.30% stop, or after
  8–12 bars. On this pool a sudden drop is the one short-horizon
  pattern that has historically bounced, and at minimum size a round
  trip's costs sit near their floor.

A shared drawdown breaker flattens the position and parks the bot if
equity falls 6% below its peak — far inside the race's 25% guardrail.

## Dev-window grade (official harness, `grade-local`)

- Net PnL **+3.541 USDC** (dev gate: above 0)
- **28 trades**, max drawdown **0.49%** (guardrail: ≤ 25%)
- Still **+0.82 USDC** with every fee doubled
- Two executions reproduced byte for byte

## Layout

- `main.py` — the bot (Python 3.13, standard library only)
- `vendor/makefun_bars.py` — the kit's protocol shim, copied byte for byte
- `.makefun/owner.json` — the make.fun claim file for this entry
