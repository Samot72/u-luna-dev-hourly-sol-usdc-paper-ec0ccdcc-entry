"""Harbor Gate Rotation — causal hourly paper-trading bot (bars-replay/v1).

Design notes (forward 72h window, no warm-up history, 25% weight cap,
10 bps fee + 5 bps slippage + pool impact on every fill):

* Turnover is the enemy: a round trip costs roughly 40-55 bps all-in, so
  this bot rebalances at most every 18 bars and only moves a position when
  it is at least 4% of equity away from target.  Hourly churn was tested
  on the dev window and lost to buy-and-hold; sparse rotation did not.
* Bar 0 buys a defensive core (SOL + WETH at the cap) so a rising tape is
  never missed entirely while the first signals form.  JITOSOL is skipped
  as a core leg: it duplicates SOL exposure with an extra pool hop.
* From bar 4, every 18 bars, symbols are ranked by a volatility-penalised
  multi-horizon momentum score (3/6/12/24-bar log returns, each scaled by
  sqrt(horizon) so horizons are comparable).  Exposure is gated by market
  breadth — the median 6-bar return and how many symbols are rising:
  strong tape -> top 4 near full exposure; mild tape -> top 3; a falling
  tape that is stabilising (3-bar median positive) -> top 2 probe; a
  falling tape -> a single 12% relative-strength probe, the rest cash.
  The probe floor also keeps the trade count above the 8-trade guardrail
  even in a window where the gate stays shut the whole time.
* Between rebalances only catastrophic risk exits run (checked every 3
  bars): a held symbol down 10%+ over 6 bars, or worth 10%+ under its
  cost, is sold.  Anything milder is left to the next scheduled gate —
  halving into every dip and re-buying the bounce was tested on the dev
  window and churned away several percent, as did an early-rebalance
  "confirmed turn" trigger: in a whipsaw tape every bear-market rally
  looks confirmed for a few bars.  Rebalances happen on schedule only.
* Deterministic: no clock, no randomness, no network, no files.  Orders
  decided on a bar fill at the next open; sells are sent before buys and
  buys are capped by cash on hand because sell proceeds cannot fund a
  buy in the same reply.
"""

import math
import os
import statistics
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

CORE = (("SOL", 0.249), ("WETH", 0.249))
FIRST_REBALANCE = 4
REBALANCE_EVERY = 18
BAND = 0.04            # min |current - target| as a fraction of equity to trade
MAX_SLIPPAGE_BPS = 250
HORIZONS = ((3, 1.0), (6, 1.5), (12, 1.0), (24, 0.7))
VOL_PENALTY = 0.3

history = {}           # symbol -> [close, ...] in arrival order
fills_filled = 0
orders_sent = 0
last_rebalance = -10 ** 9
core_done = False


def logret(closes, bars):
    if len(closes) <= bars:
        return None
    return math.log(closes[-1] / closes[-1 - bars])


def score(symbol):
    closes = history.get(symbol, [])
    total = 0.0
    weight = 0.0
    for bars, w in HORIZONS:
        r = logret(closes, bars)
        if r is not None:
            total += w * r / math.sqrt(bars)
            weight += w
    if weight == 0:
        return 0.0
    if len(closes) >= 7:
        rets = [math.log(closes[i] / closes[i - 1])
                for i in range(max(1, len(closes) - 12), len(closes))]
        if len(rets) > 1:
            total -= VOL_PENALTY * statistics.pstdev(rets) * weight
    return total / weight


def median_ret(symbols, bars):
    vals = []
    for s in symbols:
        closes = history.get(s, [])
        r = logret(closes, min(bars, len(closes) - 1)) if len(closes) > 1 else None
        if r is not None:
            vals.append(r)
    return statistics.median(vals) if vals else 0.0


def breadth(symbols, bars):
    up = 0
    seen = 0
    for s in symbols:
        closes = history.get(s, [])
        if len(closes) > 1:
            r = logret(closes, min(bars, len(closes) - 1))
            seen += 1
            if r is not None and r > 0:
                up += 1
    return up, seen


def position_value(state, symbol):
    held = state.positions.get(symbol)
    return state.value(symbol, held.qty) if held else 0


def target_weights(state, symbols):
    ranked = sorted(symbols, key=lambda s: (-score(s), s))
    med6 = median_ret(symbols, 6)
    med3 = median_ret(symbols, 3)
    up, seen = breadth(symbols, 6)
    if med6 > 0.003 and seen and up >= 5:
        chosen, exposure = ranked[:4], 0.97
    elif med6 > 0:
        chosen, exposure = ranked[:3], 0.74
    elif med3 > 0:
        chosen, exposure = ranked[:2], 0.37
    else:
        chosen, exposure = ranked[:1], 0.12
    # Rank-decayed weights, each capped just under the 25% weight cap.
    raw = [1.0 / (1.0 + 0.35 * i) for i in range(len(chosen))]
    total = sum(raw)
    cap = state.hello["caps"]["max_weight_bps"] / 10000.0 - 0.001
    return {s: min(cap, exposure * r / total) for s, r in zip(chosen, raw)}


def rebalance_orders(state, symbols):
    weights = target_weights(state, symbols)
    equity = state.equity
    sells = []
    for s in symbols:
        current = position_value(state, s)
        target = equity * weights.get(s, 0.0)
        if current - target > equity * BAND and s in state.positions:
            qty = state.positions[s].qty
            if target <= 0:
                sell_qty = qty
            else:
                sell_qty = qty * int(current - target) // current
            if sell_qty > 0:
                sells.append({"side": "sell", "symbol": s, "qty": sell_qty,
                              "max_slippage_bps": MAX_SLIPPAGE_BPS})
    buys = []
    wanted = []
    for s, w in weights.items():
        gap = equity * w - position_value(state, s)
        if gap > equity * BAND:
            wanted.append((s, gap))
    total_gap = sum(g for _, g in wanted)
    scale = min(1.0, state.cash / total_gap) if total_gap > 0 else 0.0
    min_notional = int(state.hello["fees"]["min_notional_quote_units"])
    for s, gap in wanted:
        amount = int(gap * scale)
        amount = min(amount, state.weight_room(s))
        if amount >= max(min_notional, 1):
            buys.append({"side": "buy", "symbol": s,
                         "notional_quote_units": amount,
                         "max_slippage_bps": MAX_SLIPPAGE_BPS})
    return sells + buys


def risk_exit_orders(state, symbols):
    orders = []
    for s in symbols:
        held = state.positions.get(s)
        if not held:
            continue
        value = position_value(state, s)
        r6 = logret(history.get(s, []), 6)
        if (r6 is not None and r6 < -0.10) or (held.cost and value < 0.90 * held.cost):
            orders.append({"side": "sell", "symbol": s, "qty": held.qty,
                           "max_slippage_bps": MAX_SLIPPAGE_BPS})
    return orders


def on_batch(state, batch):
    global fills_filled, orders_sent, last_rebalance, core_done
    for fill in batch.get("fills", []):
        if fill.get("status") == "filled":
            fills_filled += 1
    for bar in batch.get("bars", []):
        history.setdefault(bar["symbol"], []).append(int(bar["c"]))
    if state.warming_up:
        return []
    symbols = [s["symbol"] for s in state.hello["symbols"]
               if state.close(s["symbol"]) is not None]
    if not symbols:
        return []
    seq = state.seq
    orders = []
    if not core_done:
        core_done = True
        last_rebalance = seq
        min_notional = int(state.hello["fees"]["min_notional_quote_units"])
        for symbol, weight in CORE:
            if symbol in symbols:
                amount = min(int(state.equity * weight), state.weight_room(symbol),
                             state.cash)
                if amount >= max(min_notional, 1):
                    orders.append({"side": "buy", "symbol": symbol,
                                   "notional_quote_units": amount,
                                   "max_slippage_bps": MAX_SLIPPAGE_BPS})
    else:
        scheduled = (seq >= FIRST_REBALANCE
                     and (seq - FIRST_REBALANCE) % REBALANCE_EVERY == 0)
        if scheduled:
            orders = rebalance_orders(state, symbols)
            last_rebalance = seq
        elif seq % 3 == 0 and seq > FIRST_REBALANCE:
            orders = risk_exit_orders(state, symbols)
        # Guardrail insurance: if fills are scarce late in a 72-bar window,
        # rotate a small probe so the 8-trade minimum is safely cleared.
        if not orders and seq in (62, 66) and fills_filled + orders_sent < 10:
            ranked = sorted(symbols, key=lambda s: (-score(s), s))
            probe = next((s for s in ranked if s not in state.positions), None)
            if probe is not None and state.cash > state.equity // 20:
                amount = min(state.equity // 20, state.weight_room(probe),
                             state.cash)
                min_notional = int(state.hello["fees"]["min_notional_quote_units"])
                if amount >= max(min_notional, 1):
                    orders = [{"side": "buy", "symbol": probe,
                               "notional_quote_units": amount,
                               "max_slippage_bps": MAX_SLIPPAGE_BPS}]
    cap = state.hello["caps"]["max_orders_per_bar"]
    orders = orders[:cap]
    orders_sent += len(orders)
    return orders


if __name__ == "__main__":
    makefun_bars.run(on_batch)
