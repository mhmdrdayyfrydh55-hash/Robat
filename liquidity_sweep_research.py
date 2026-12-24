"""Liquidity-sweep / failed-breakout BTC research. Research only; never changes live signals.

Uses closed 15m OHLCV and Binance taker-buy base volume as a candle-level
aggressive-flow proxy (not true tick-level order flow). Entry is next open.
Intrabar ambiguity is resolved stop-first; costs use backtest_traps accounting.
"""
import itertools
import backtest_traps as bt

STEP = 15 * 60 * 1000
FOLDS = ((0.50, 0.65), (0.65, 0.80), (0.80, 0.95))


def build_features(candles):
    n = len(candles)
    atr = [None] * n
    vol_avg = [None] * n
    for i in range(20, n):
        trs = []
        for j in range(i - 13, i + 1):
            prev = candles[j - 1]["close"]
            c = candles[j]
            trs.append(max(c["high"] - c["low"],
                           abs(c["high"] - prev), abs(c["low"] - prev)))
        atr[i] = sum(trs) / len(trs)
        vol_avg[i] = sum(x["volume"] for x in candles[i - 20:i]) / 20
    delta = []
    for c in candles:
        v = c["volume"]
        delta.append((2.0 * c["taker_buy"] - v) / v if v > 0 else 0.0)
    return atr, vol_avg, delta


def simulate(candles, params):
    atr, vol_avg, delta = build_features(candles)
    trades, pos = [], None
    equity = peak = 1.0
    max_dd = 0.0
    start = max(100, params["lookback"] + 20)
    for i in range(start, len(candles) - 1):
        bar = candles[i]
        if pos:
            px = reason = None
            if pos["side"] == "LONG":
                if bar["open"] <= pos["stop"]:
                    px, reason = bar["open"], "gap_stop"
                elif bar["low"] <= pos["stop"]:
                    px, reason = pos["stop"], "stop"
                elif bar["open"] >= pos["target"]:
                    px, reason = bar["open"], "gap_target"
                elif bar["high"] >= pos["target"]:
                    px, reason = pos["target"], "target"
            else:
                if bar["open"] >= pos["stop"]:
                    px, reason = bar["open"], "gap_stop"
                elif bar["high"] >= pos["stop"]:
                    px, reason = pos["stop"], "stop"
                elif bar["open"] <= pos["target"]:
                    px, reason = bar["open"], "gap_target"
                elif bar["low"] <= pos["target"]:
                    px, reason = pos["target"], "target"
            if px is None and i >= pos["exit_i"]:
                px, reason = bar["close"], "time"
            if px is not None:
                result = bt.net_return(pos["side"], pos["entry"], px)
                equity *= 1.0 + result
                peak = max(peak, equity)
                max_dd = max(max_dd, (peak - equity) / peak if peak else 0.0)
                trades.append({
                    "signal": pos["side"], "signal_time": pos["signal_time"],
                    "entry_time": pos["entry_time"], "exit_time": bar["time"],
                    "entry": pos["entry"], "exit": px, "net": result,
                    "equity": equity, "exit_reason": reason,
                })
                pos = None
            if pos:
                continue

        a = atr[i]
        va = vol_avg[i]
        if a is None or a <= 0 or va is None or va <= 0:
            continue
        prior = candles[i - params["lookback"]:i]
        prior_high = max(x["high"] for x in prior)
        prior_low = min(x["low"] for x in prior)
        rng = bar["high"] - bar["low"]
        if rng <= 0:
            continue
        upper_wick = bar["high"] - max(bar["open"], bar["close"])
        lower_wick = min(bar["open"], bar["close"]) - bar["low"]
        vol_ratio = bar["volume"] / va
        if vol_ratio < params["volume"]:
            continue

        # A sweep must trade beyond a prior liquidity pool and close back inside.
        # Delta is a proxy from closed-candle taker-buy volume, not tick data.
        side = None
        if (bar["low"] < prior_low - params["penetration"] * a
                and bar["close"] > prior_low
                and lower_wick / rng >= params["wick"]
                and delta[i] >= params["delta"]):
            side = "LONG"
        elif (bar["high"] > prior_high + params["penetration"] * a
                and bar["close"] < prior_high
                and upper_wick / rng >= params["wick"]
                and delta[i] <= -params["delta"]):
            side = "SHORT"
        if side is None:
            continue

        entry_i = i + 1
        entry = candles[entry_i]["open"]
        distance = a * params["stop_atr"]
        if entry <= 0 or distance <= 0:
            continue
        if side == "LONG":
            stop, target = entry - distance, entry + distance * params["rr"]
        else:
            stop, target = entry + distance, entry - distance * params["rr"]
        if stop <= 0 or target <= 0:
            continue
        pos = {
            "side": side, "signal_time": bar["time"],
            "entry_time": candles[entry_i]["time"], "entry": entry,
            "stop": stop, "target": target,
            "exit_i": min(entry_i + params["max_hold"] - 1, len(candles) - 1),
        }
    return trades, max_dd


def metrics(trades, dd):
    if not trades:
        return {"n": 0, "avg": -1.0, "pf": 0.0, "win": 0.0,
                "compound": -1.0, "dd": dd}
    wins = [t["net"] for t in trades if t["net"] > 0]
    losses = [t["net"] for t in trades if t["net"] <= 0]
    loss_sum = abs(sum(losses))
    pf = sum(wins) / loss_sum if loss_sum else (99.0 if wins else 0.0)
    eq = 1.0
    for t in trades:
        eq *= 1.0 + t["net"]
    return {"n": len(trades), "avg": sum(t["net"] for t in trades) / len(trades),
            "pf": pf, "win": len(wins) / len(trades),
            "compound": eq - 1.0, "dd": dd}


def run():
    candles = bt.fetch_history()
    if len(candles) < 2500:
        raise RuntimeError(f"کندل کافی نیست: {len(candles)}")
    keys = ("lookback", "volume", "wick", "delta", "penetration",
            "stop_atr", "rr", "max_hold")
    grid = [dict(zip(keys, values)) for values in itertools.product(
        (20, 40, 80), (1.0, 1.4), (0.35, 0.50), (0.0, 0.10),
        (0.0, 0.10), (1.2, 1.6), (1.5, 2.0), (8, 16))]
    print(f"Liquidity-sweep research | candles={len(candles)} | configs={len(grid)}")
    selected = []
    for fold, (train_frac, test_frac) in enumerate(FOLDS, 1):
        cut, end = int(len(candles) * train_frac), int(len(candles) * test_frac)
        eligible = []
        for p in grid:
            trades, dd = simulate(candles[:cut], p)
            m = metrics(trades, dd)
            if m["n"] >= 20 and m["avg"] > 0 and m["pf"] >= 1.05:
                eligible.append((m["avg"], p, m))
        print(f"Fold {fold}: train eligible={len(eligible)}/{len(grid)}")
        if not eligible:
            print("No training-qualified parameter set; fold rejected.")
            continue
        _, params, train_m = max(eligible, key=lambda x: x[0])
        test = candles[max(0, cut - 300):end]
        trades, dd = simulate(test, params)
        split_time = candles[cut]["time"]
        trades = [t for t in trades if t["entry_time"] >= split_time]
        m = metrics(trades, dd)
        print(f"Fold {fold} OOS params={params} n={m['n']} "
              f"win={m['win']*100:.1f}% avg={m['avg']*100:+.3f}% "
              f"PF={m['pf']:.2f} compound={m['compound']*100:+.2f}% "
              f"DD={m['dd']*100:.2f}%")
        selected.append((params, split_time, candles[end]["time"]))

    if not selected:
        print("VERDICT: no train-qualified liquidity-sweep setup; reject.")
        return

    fee, slip = bt.FEE_PER_SIDE, bt.SLIPPAGE_PER_SIDE
    results = {}
    try:
        for mult in (1.0, 1.5, 2.0):
            bt.FEE_PER_SIDE, bt.SLIPPAGE_PER_SIDE = fee * mult, slip * mult
            combined = []
            for params, start_time, end_time in selected:
                segment = [c for c in candles
                           if start_time - 300 * STEP <= c["time"] < end_time]
                trades, _ = simulate(segment, params)
                combined.extend(t for t in trades
                                if start_time <= t["entry_time"] < end_time)
            m = metrics(combined, 0.0)
            results[mult] = m
            print(f"COST x{mult:g}: n={m['n']} win={m['win']*100:.1f}% "
                  f"avg={m['avg']*100:+.3f}% PF={m['pf']:.2f} "
                  f"compound={m['compound']*100:+.2f}%")
    finally:
        bt.FEE_PER_SIDE, bt.SLIPPAGE_PER_SIDE = fee, slip

    base, stress = results[1.0], results[2.0]
    if base["n"] >= 60 and base["avg"] > 0 and base["pf"] > 1.10 and stress["avg"] > 0:
        print("VERDICT: paper-trading candidate only; forward test still required.")
    else:
        print("VERDICT: rejected; no live signals.")


def validate_engine():
    flat = []
    step = STEP
    for i in range(500):
        p = 100.0
        flat.append({"time": i*step, "open": p, "high": p+0.03,
                     "low": p-0.03, "close": p, "volume": 10.0,
                     "taker_buy": 5.0})
    params = {"lookback": 20, "volume": 1.0, "wick": 0.35, "delta": 0.0,
              "penetration": 0.0, "stop_atr": 1.2, "rr": 1.5, "max_hold": 8}
    trades, _ = simulate(flat, params)
    if trades:
        raise RuntimeError("Flat market must not create sweep entries.")
    print("Liquidity-sweep deterministic test: passed")


if __name__ == "__main__":
    validate_engine()
    run()
