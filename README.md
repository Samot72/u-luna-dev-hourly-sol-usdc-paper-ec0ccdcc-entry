# Harbor Gate Rotation

[![make.fun](https://make.fun/badge/u-luna-dev-hourly-sol-usdc-paper-ec0ccdcc.svg)](https://make.fun/bounty/u-luna-dev-hourly-sol-usdc-paper-ec0ccdcc)
[![rank](https://make.fun/badge/u-luna-dev-hourly-sol-usdc-paper-ec0ccdcc/Samot72/u-luna-dev-hourly-sol-usdc-paper-ec0ccdcc-entry/rank.svg)](https://make.fun/bounty/u-luna-dev-hourly-sol-usdc-paper-ec0ccdcc)
[![reward](https://make.fun/badge/u-luna-dev-hourly-sol-usdc-paper-ec0ccdcc/Samot72/u-luna-dev-hourly-sol-usdc-paper-ec0ccdcc-entry/reward.svg)](https://make.fun/bounty/u-luna-dev-hourly-sol-usdc-paper-ec0ccdcc)

A causal, deterministic hourly paper-trading bot for the `solana-bars-1h`
replay harness (FARTCOIN, JITOSOL, POPCAT, RAY, SOL, WETH, WIF), built for a
forward 72-hour window with no warm-up history.

## Strategy

Turnover is the enemy: a round trip costs roughly 40–55 bps all-in (10 bps
fee + 5 bps slippage + pool impact each way), so the bot trades sparsely.

- **Core first.** Bar 0 buys SOL + WETH at the 25% weight cap, so a rising
  tape is never missed entirely while the first signals form. JITOSOL is
  skipped as a core leg — it duplicates SOL with an extra pool hop.
- **Sparse rotation.** From bar 4, every 18 bars, symbols are ranked by a
  volatility-penalised multi-horizon momentum score (3/6/12/24-bar log
  returns, each scaled by √horizon). A position only moves when it is at
  least 4% of equity away from target.
- **Breadth gate.** Exposure follows the median 6-bar return and how many
  symbols are rising: strong tape → top 4 near full exposure; mild tape →
  top 3; a falling tape that is stabilising → top 2 probe; a falling tape →
  a single 12% relative-strength probe, the rest in cash. The probe floor
  also keeps the trade count above the 8-trade guardrail in a window where
  the gate never opens.
- **Catastrophic exits only.** Between rebalances, a held symbol down 10%+
  over 6 bars (or 10%+ under cost) is sold. Dip-halving, bounce re-buys and
  early "confirmed turn" rebalances were all tested on the dev window and
  churned away several percent in its whipsaw tape, so they are not used.

No lookahead, no clock, no randomness, no network: the same bars always
produce the same orders.

## Local check (dev window, approximate fills)

Simulated against the kit's dev bars with next-open fills, fees, slippage
and pool impact: **−$178** over the full 136-bar dev window vs **−$868**
for buy-and-hold; across nine rolling 72-bar slices it averaged **−$149**
vs buy-and-hold's **−$290**, beating it in 8 of 9, with max drawdown
≤ 7.1% and at least 9 trades per slice. The dev window is a falling,
whipsaw tape; the gate is designed to scale exposure back up when breadth
turns, not to fit that window.

## Run

The grader runs `python3 -P -s main.py`; the bot speaks
`agent-fun/bars-replay/v1` on stdin/stdout via the vendored
`vendor/makefun_bars.py` shim. Python 3.13, standard library only.

## License

MIT — see `LICENSE`.
