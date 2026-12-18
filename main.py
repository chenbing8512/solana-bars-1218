#!/usr/bin/env python3
"""Regime-gated cross-sectional momentum rotation for hourly Solana bars.

The scored window is only 72 hourly bars, long-only, with a 25% per-symbol
weight cap and roughly 15 bps of fee+slippage per leg.  Beating an equal
weight buy-and-hold therefore needs two things at once: real exposure when
the tape rises, and the discipline to sit in cash when it falls.  This bot

  * seeds a modest liquid basket on the first bar (no history exists yet,
    and waiting half a day would forfeit a rally that starts immediately),
  * then, once ~8 bars of history exist, rebalances every 4 bars into the
    strongest symbols by a blend of 6/12/24h momentum and EMA trend,
  * scales total exposure by a market-regime gauge (median momentum), so a
    falling tape is mostly cash rather than a slower way to lose,
  * cuts any position that falls 6% from cost or 5% from its post-entry
    peak, and liquidates everything if portfolio drawdown reaches 8%,
  * sizes down in high-volatility names and refuses to churn: a rebalance
    only trades when the weight gap exceeds 3 points of equity, which keeps
    fee drag far below the moves being harvested.

Deterministic, standard library only, no clock/network/randomness.  It
speaks agent-fun/bars-replay/v1 directly: one JSON reply per batch.
"""
import json
import math
import sys

MAX_SLIPPAGE_BPS = 250
SEED_BASKET = ("SOL", "WETH", "JITOSOL", "RAY")
SEED_WEIGHT = 0.06            # 24% invested until momentum history exists
REBALANCE_EVERY = 6
FIRST_REBALANCE = 12
MAX_WEIGHT = 0.24             # just under the 25% cap
MIN_GAP = 0.05                # ignore weight gaps under 5pp of equity
STOP_FROM_COST = -0.06
TRAIL_FROM_PEAK = -0.05
PORTFOLIO_DD_STOP = -0.08
COOLDOWN_BARS = 12


def ema(values, span):
    if not values:
        return None
    k = 2.0 / (span + 1.0)
    out = values[0]
    for v in values[1:]:
        out += k * (v - out)
    return out


def ret(values, bars):
    if len(values) <= bars or values[-1 - bars] <= 0:
        return 0.0
    return values[-1] / values[-1 - bars] - 1.0


def hourly_vol(values, bars=12):
    tail = values[-(bars + 1):]
    if len(tail) < 4:
        return 0.01
    rs = [math.log(tail[i] / tail[i - 1]) for i in range(1, len(tail)) if tail[i - 1] > 0]
    if len(rs) < 3:
        return 0.01
    mean = sum(rs) / len(rs)
    return math.sqrt(sum((r - mean) ** 2 for r in rs) / len(rs))


def median(xs):
    s = sorted(xs)
    n = len(s)
    return s[n // 2] if n % 2 else 0.5 * (s[n // 2 - 1] + s[n // 2]) if n else 0.0


class Bot:
    def __init__(self, hello):
        self.hello = hello
        self.symbols = [s["symbol"] for s in hello["symbols"]]
        self.meta = {s["symbol"]: s for s in hello["symbols"]}
        self.quote_scale = hello["capital"]["quote_scale"]
        self.min_notional = int(hello["fees"]["min_notional_quote_units"])
        self.max_orders = hello["caps"]["max_orders_per_bar"]
        self.warmup = hello.get("warmup_bars", 0)
        self.closes = {s: [] for s in self.symbols}
        self.latest = {}
        self.cash = int(hello["capital"]["quote_units"])
        self.equity = self.cash
        self.positions = {}          # symbol -> (qty, cost)
        self.peak_equity = self.equity
        self.entry_peak = {}         # symbol -> best close since held
        self.cooldown_until = -1
        self.seeded = False
        self.order_no = 0

    # -- account helpers -------------------------------------------------
    def value(self, symbol, qty=None):
        bar = self.latest.get(symbol)
        if bar is None:
            return 0
        if qty is None:
            qty = self.positions.get(symbol, (0, 0))[0]
        m = self.meta[symbol]
        return qty * int(bar["c"]) * 10 ** self.quote_scale // 10 ** (m["qty_scale"] + m["price_scale"])

    def weight(self, symbol):
        return self.value(symbol) / self.equity if self.equity > 0 else 0.0

    def buy(self, orders, symbol, notional, budget):
        notional = int(min(notional, budget[0]))
        if notional < self.min_notional or len(orders) >= self.max_orders:
            return
        self.order_no += 1
        orders.append({"side": "buy", "client_id": f"b{self.order_no}", "symbol": symbol,
                       "notional_quote_units": str(notional), "max_slippage_bps": MAX_SLIPPAGE_BPS})
        budget[0] -= notional

    def sell(self, orders, symbol, qty):
        if qty <= 0 or len(orders) >= self.max_orders:
            return
        self.order_no += 1
        orders.append({"side": "sell", "client_id": f"s{self.order_no}", "symbol": symbol,
                       "qty": str(int(qty)), "max_slippage_bps": MAX_SLIPPAGE_BPS})

    # -- strategy ---------------------------------------------------------
    def score(self, symbol):
        c = self.closes[symbol]
        if len(c) < 4:
            return -1e9, 0.0
        mom = 0.45 * ret(c, 6) + 0.35 * ret(c, 12) + 0.20 * ret(c, min(24, len(c) - 1))
        fast, slow = ema(c[-18:], 6), ema(c[-36:], 18)
        trend = (fast / slow - 1.0) if slow else 0.0
        vol = hourly_vol(c)
        # Reward momentum per unit of chop; a wild name must earn its slot.
        return (mom + 0.6 * trend) / (0.004 + vol), vol

    def targets(self):
        scored = []
        for s in self.symbols:
            if self.closes[s]:
                sc, vol = self.score(s)
                scored.append((sc, s, vol, ret(self.closes[s], 12)))
        if not scored:
            return {}
        regime = median([x[3] for x in scored])
        regime24 = median([ret(self.closes[s], 24) for s in self.symbols if len(self.closes[s]) > 24] or [regime])
        sol_mom = ret(self.closes.get("SOL", []), 12)
        gauge = 0.45 * regime + 0.30 * regime24 + 0.25 * sol_mom
        if gauge > 0.015:
            exposure = 0.96
        elif gauge > 0.006:
            exposure = 0.75
        elif gauge > 0.0:
            exposure = 0.45
        elif gauge > -0.01:
            exposure = 0.18
        else:
            exposure = 0.0
        scored.sort(reverse=True)
        picked = []
        for sc, s, vol, mom12 in scored:
            if len(picked) >= 4:
                break
            # A name must be rising on its own, not merely falling slowest:
            # bounce-chasing in a down tape is how fee drag compounds.
            if mom12 < 0.004 or ret(self.closes[s], 6) < 0:
                continue
            if len(self.closes[s]) > 24 and ret(self.closes[s], 24) < -0.01:
                continue
            if sc <= 0.5 or vol > 0.04:
                continue
            picked.append((sc, s, vol))
        if not picked or exposure == 0.0:
            return {}
        total = sum(max(sc, 0.05) for sc, _, _ in picked)
        out = {}
        for sc, s, vol in picked:
            w = exposure * max(sc, 0.05) / total
            if vol > 0.025:
                w *= 0.5
            out[s] = min(w, MAX_WEIGHT)
        return out

    def on_batch(self, batch):
        seq = batch["seq"]
        for bar in batch["bars"]:
            s = bar["symbol"]
            if s in self.closes:
                self.latest[s] = bar
                m = self.meta[s]
                self.closes[s].append(int(bar["c"]) / 10 ** m["price_scale"])
        acct = batch["account"]
        self.cash = int(acct["cash_quote_units"])
        self.equity = int(acct["equity_quote_units"])
        self.positions = {p["symbol"]: (int(p["qty"]), int(p["cost_quote_units"]))
                          for p in acct["positions"]}
        self.peak_equity = max(self.peak_equity, self.equity)
        for s in list(self.entry_peak):
            if s not in self.positions:
                del self.entry_peak[s]
        for s in self.positions:
            if self.closes[s]:
                self.entry_peak[s] = max(self.entry_peak.get(s, 0.0), self.closes[s][-1])

        if seq < self.warmup or self.equity <= 0:
            return []
        orders = []
        budget = [int(self.cash * 0.99)]

        # Portfolio drawdown stop: protect the guardrail, then wait.
        if self.equity < self.peak_equity * (1 + PORTFOLIO_DD_STOP) and self.positions:
            for s, (qty, _cost) in sorted(self.positions.items()):
                self.sell(orders, s, qty)
            self.cooldown_until = seq + COOLDOWN_BARS
            self.peak_equity = self.equity
            return orders

        # Per-position stops run every bar, rebalance or not.
        stopped = set()
        for s, (qty, cost) in sorted(self.positions.items()):
            val = self.value(s, qty)
            peak = self.entry_peak.get(s, 0.0)
            last = self.closes[s][-1] if self.closes[s] else 0.0
            if (cost > 0 and val < cost * (1 + STOP_FROM_COST)) or \
               (peak > 0 and last < peak * (1 + TRAIL_FROM_PEAK) and val > cost):
                self.sell(orders, s, qty)
                stopped.add(s)
        if orders:
            return orders
        if seq <= self.cooldown_until:
            return []

        if not self.seeded and not self.positions:
            self.seeded = True
            for s in SEED_BASKET:
                if s in self.latest:
                    self.buy(orders, s, self.equity * SEED_WEIGHT, budget)
            return orders

        if seq < FIRST_REBALANCE or (seq - FIRST_REBALANCE) % REBALANCE_EVERY:
            return []
        want = self.targets()
        # Sells first (their proceeds cannot fund this bar's buys anyway).
        for s, (qty, _cost) in sorted(self.positions.items()):
            w = self.weight(s)
            goal = want.get(s, 0.0)
            if goal == 0.0:
                self.sell(orders, s, qty)
            elif w - goal > MIN_GAP:
                self.sell(orders, s, qty * (w - goal) / w)
        for s, goal in sorted(want.items(), key=lambda kv: -kv[1]):
            gap = goal - self.weight(s)
            if gap > MIN_GAP:
                self.buy(orders, s, self.equity * gap, budget)
        return orders


def main():
    bot = None
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        msg = json.loads(line)
        kind = msg.get("type")
        if kind == "hello":
            bot = Bot(msg)
        elif kind == "batch" and bot is not None:
            orders = bot.on_batch(msg)
            sys.stdout.write(json.dumps(
                {"type": "reply", "seq": msg["seq"], "orders": orders},
                separators=(",", ":")) + "\n")
            sys.stdout.flush()
        elif kind == "done":
            return


if __name__ == "__main__":
    main()
