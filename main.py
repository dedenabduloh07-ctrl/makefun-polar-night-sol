"""Polar Night SOL: hourly momentum rotation across the 7-symbol universe.

Every 6 bars, rank symbols by a blend of 12h and 24h momentum, hold the
top three with positive momentum at roughly a quarter of equity each
(the per-symbol cap), and exit anything that falls out of the top three,
drops 6% from cost, or loses its 12h momentum. Cash is kept when no
symbol has positive momentum, which is how the bot can beat buy-and-hold
in a falling window. Deterministic: no clock, no randomness.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

HISTORY = {}
ENTRY_SEQ = {}
REBALANCE_EVERY = 6
MAX_HOLD_BARS = 42
STOP_RATIO = 0.94
# Take profit on a fast +18% run: hourly memecoin spikes mean-revert hard.
TAKE_PROFIT_RATIO = 1.18


def momentum(closes, lookback):
    if len(closes) <= lookback or closes[-lookback - 1] <= 0:
        return None
    return closes[-1] / closes[-lookback - 1] - 1.0


def score(symbol):
    closes = HISTORY.get(symbol, [])
    m12 = momentum(closes, 12)
    m24 = momentum(closes, 24)
    if m12 is None:
        return None
    if m24 is None:
        return m12
    return 0.6 * m12 + 0.4 * m24


def on_batch(state, batch):
    for bar in batch["bars"]:
        HISTORY.setdefault(bar["symbol"], []).append(int(bar["c"]))
    if state.warming_up:
        return []
    seq = state.seq
    orders = []
    held = dict(state.positions)

    # Exits first: stop-loss, stale holds, dead momentum.
    for symbol, holding in list(held.items()):
        value = state.value(symbol, holding.qty)
        m12 = momentum(HISTORY.get(symbol, []), 12)
        stop = holding.cost > 0 and (
            value < STOP_RATIO * holding.cost
            or value > TAKE_PROFIT_RATIO * holding.cost
        )
        stale = seq - ENTRY_SEQ.get(symbol, seq) >= MAX_HOLD_BARS
        dead = m12 is not None and m12 < -0.01
        if stop or stale or dead:
            orders.append({
                "side": "sell", "symbol": symbol, "qty": holding.qty,
                "max_slippage_bps": 200,
            })
            del held[symbol]
            ENTRY_SEQ.pop(symbol, None)

    if seq % REBALANCE_EVERY != 0:
        return orders

    ranked = []
    for symbol in state.symbols:
        s = score(symbol)
        if s is not None and s > 0.005:
            ranked.append((s, symbol))
    ranked.sort(reverse=True)
    # Breadth filter: a lone green symbol in a red market is usually a
    # trap, so demand either broad strength or a very strong leader.
    if len(ranked) < 3 and not (ranked and ranked[0][0] > 0.03):
        wanted = []
    else:
        wanted = [symbol for _, symbol in ranked[:3]]

    # Rotate out of anything no longer wanted.
    for symbol, holding in list(held.items()):
        if symbol not in wanted:
            orders.append({
                "side": "sell", "symbol": symbol, "qty": holding.qty,
                "max_slippage_bps": 200,
            })
            del held[symbol]
            ENTRY_SEQ.pop(symbol, None)

    # Buy wanted symbols we do not hold, sized under the weight cap and
    # skipped when the pool is too thin for the size.
    cash = state.cash
    for symbol in wanted:
        if symbol in held or len(orders) >= 12:
            continue
        room = state.weight_room(symbol)
        target = min(room, state.equity * 24 // 100, cash * 90 // 100)
        if target < 5_000_000:  # below $5, not worth the fees
            continue
        impact = state.impact_bps(symbol, target)
        if impact is not None and impact > 80:
            target = target // 2
            if target < 5_000_000:
                continue
        orders.append({
            "side": "buy", "symbol": symbol,
            "notional_quote_units": target, "max_slippage_bps": 150,
        })
        cash -= target
        ENTRY_SEQ[symbol] = seq
    return orders


if __name__ == "__main__":
    makefun_bars.run(on_batch)
