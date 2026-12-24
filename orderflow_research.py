"""Causal BTC order-flow + multi-timeframe trend research. Research only; never emits live signals."""
import itertools
import backtest_traps as bt

STEP = 15 * 60 * 1000
FOLDS = ((0.50, 0.65), (0.65, 0.80), (0.80, 0.95))


def ema_series(values, period):
    out = [None] * len(values)
    if len(values) < period:
        return out
    v = sum(values[:period]) / period
    out[period - 1] = v
    a = 2.0 / (period + 1.0)
    for i in range(period, len(values)):
        v = a * values[i] + (1 - a) * v
        out[i] = v
    return out


def indicators(candles):
    closes = [c["close"] for c in candles]
    hourly = bt.detector.aggregate_closed_candles(candles, 4)
    fourh = bt.detector.aggregate_closed_candles(candles, 16)
    h1_fast = ema_series([x["close"] for x in hourly], 20)
    h1_slow = ema_series([x["close"] for x in hourly], 50)
    h4_fast = ema_series([x["close"] for x in fourh], 20)
    h1_times = [x["time"] for x in hourly]
    h4_times = [x["time"] for x in fourh]
    ema50 = ema_series(closes, 50)
    atr = [None] * len(candles)
    for i in range(14, len(candles)):
        tr = []
        for j in range(i - 13, i + 1):
            p = closes[j - 1]
            c = candles[j]
            tr.append(max(c["high"] - c["low"], abs(c["high"] - p), abs(c["low"] - p)))
        atr[i] = sum(tr) / 14
    vol_sma = [None] * len(candles)
    for i in range(20, len(candles)):
        vol_sma[i] = sum(c["volume"] for c in candles[i-20:i]) / 20
    # Binance kline taker_buy is base-asset volume. Delta is estimated as
    # aggressive buy volume minus aggressive sell volume, divided by total.
    delta = []
    for c in candles:
        v = c["volume"]
        delta.append((2 * c["taker_buy"] - v) / v if v > 0 else 0.0)
    return (hourly, fourh, h1_fast, h1_slow, h4_fast, h1_times,
            h4_times, ema50, atr, vol_sma, delta)


def simulate(candles, params):
    from bisect import bisect_right
    (hourly, fourh, h1f, h1s, h4f, h1t, h4t,
     ema50, atr, vol_sma, delta) = indicators(candles)
    trades, pos = [], None
    equity = peak = 1.0
    max_dd = 0.0
    for i in range(500, len(candles) - 1):
        bar = candles[i]
        if pos:
            px = reason = None
            if pos["side"] == "LONG":
                if bar["open"] <= pos["stop"]: px, reason = bar["open"], "gap_stop"
                elif bar["low"] <= pos["stop"]: px, reason = pos["stop"], "stop"
                elif bar["open"] >= pos["target"]: px, reason = bar["open"], "gap_target"
                elif bar["high"] >= pos["target"]: px, reason = pos["target"], "target"
            else:
                if bar["open"] >= pos["stop"]: px, reason = bar["open"], "gap_stop"
                elif bar["high"] >= pos["stop"]: px, reason = pos["stop"], "stop"
                elif bar["open"] <= pos["target"]: px, reason = bar["open"], "gap_target"
                elif bar["low"] <= pos["target"]: px, reason = pos["target"], "target"
            if px is None and i >= pos["exit_i"]: px, reason = bar["close"], "time"
            if px is not None:
                net = bt.net_return(pos["side"], pos["entry"], px)
                equity *= 1 + net
                peak = max(peak, equity)
                max_dd = max(max_dd, (peak-equity)/peak if peak else 0)
                trades.append({"signal":pos["side"],"signal_time":pos["signal_time"],
                    "entry_time":pos["entry_time"],"exit_time":bar["time"],
                    "entry":pos["entry"],"exit":px,"net":net,"equity":equity,
                    "exit_reason":reason})
                pos = None
            if pos:
                continue
        if ema50[i] is None or atr[i] is None or atr[i] <= 0 or vol_sma[i] in (None, 0):
            continue
        close_ms = bar["time"] + STEP
        a = bisect_right(h1t, close_ms - 60*60*1000) - 1
        b = bisect_right(h4t, close_ms - 4*60*60*1000) - 1
        if a < 0 or b < 0 or h1f[a] is None or h1s[a] is None or h4f[b] is None:
            continue
        vol_ratio = bar["volume"] / vol_sma[i]
        if vol_ratio < params["vol_ratio"]:
            continue
        prior_high = max(x["high"] for x in candles[i-4:i])
        prior_low = min(x["low"] for x in candles[i-4:i])
        up = h1f[a] > h1s[a] and fourh[b]["close"] > h4f[b] and bar["close"] > ema50[i]
        down = h1f[a] < h1s[a] and fourh[b]["close"] < h4f[b] and bar["close"] < ema50[i]
        side = None
        if up and delta[i] >= params["delta"] and bar["close"] > bar["open"] and bar["close"] > prior_high:
            side = "LONG"
        elif down and delta[i] <= -params["delta"] and bar["close"] < bar["open"] and bar["close"] < prior_low:
            side = "SHORT"
        if not side:
            continue
        entry_i = i + 1
        entry = candles[entry_i]["open"]
        dist = atr[i] * params["stop_atr"]
        if entry <= 0 or dist <= 0:
            continue
        stop, target = ((entry-dist, entry+dist*params["rr"]) if side=="LONG"
                        else (entry+dist, entry-dist*params["rr"]))
        if stop <= 0 or target <= 0:
            continue
        pos = {"side":side,"signal_time":bar["time"],"entry_time":candles[entry_i]["time"],
               "entry":entry,"stop":stop,"target":target,
               "exit_i":min(entry_i+15, len(candles)-1)}
    return trades, max_dd


def metrics(trades, dd):
    if not trades:
        return {"n":0,"avg":-1.0,"pf":0.0,"win":0.0,"compound":-1.0,"dd":dd}
    wins=[t["net"] for t in trades if t["net"]>0]
    losses=[t["net"] for t in trades if t["net"]<=0]
    pf=sum(wins)/abs(sum(losses)) if losses and sum(losses) else (99.0 if wins else 0.0)
    eq=1.0
    for t in trades: eq *= 1+t["net"]
    return {"n":len(trades),"avg":sum(t["net"] for t in trades)/len(trades),
            "pf":pf,"win":len(wins)/len(trades),"compound":eq-1,"dd":dd}


def run():
    candles=bt.fetch_history()
    if len(candles)<2500: raise RuntimeError(f"کندل کافی نیست: {len(candles)}")
    grid=[dict(zip(("delta","vol_ratio","stop_atr","rr"),x))
          for x in itertools.product((0.05,0.12),(1.0,1.3),(1.5,2.0),(1.5,2.0))]
    print(f"Order-flow research | closed candles={len(candles)} | configs={len(grid)}")
    selected=[]
    for fold,(train_frac,test_frac) in enumerate(FOLDS,1):
        cut=int(len(candles)*train_frac); end=int(len(candles)*test_frac)
        train=candles[:cut]
        ranked=[]
        for p in grid:
            tr,dd=simulate(train,p); m=metrics(tr,dd)
            if m["n"]>=25 and m["avg"]>0 and m["pf"]>=1.10:
                ranked.append((m["avg"],p,m))
        print(f"Fold {fold}: train eligible={len(ranked)}/{len(grid)}")
        if not ranked:
            print("No eligible training configuration; fold rejected.")
            continue
        _,p,tm=max(ranked,key=lambda z:z[0])
        test=candles[max(0,cut-600):end]
        tr,dd=simulate(test,p)
        tr=[t for t in tr if t["entry_time"]>=candles[cut]["time"]]
        m=metrics(tr,dd)
        print(f"Fold {fold} OOS params={p} n={m['n']} win={m['win']*100:.1f}% "
              f"avg={m['avg']*100:+.3f}% PF={m['pf']:.2f} "
              f"compound={m['compound']*100:+.2f}% DD={m['dd']*100:.2f}%")
        selected.append((p,candles[cut]["time"],end))
    if not selected:
        print("VERDICT: no train-qualified strategy; reject, live remains disabled.")
        return
    old_fee,old_slip=bt.FEE_PER_SIDE,bt.SLIPPAGE_PER_SIDE
    try:
        for mult in (1.0,1.5,2.0):
            bt.FEE_PER_SIDE=old_fee*mult; bt.SLIPPAGE_PER_SIDE=old_slip*mult
            all_tr=[]
            for p,start,end in selected:
                segment=[c for c in candles if start-600*STEP<=c["time"]<candles[end]["time"]]
                tr,dd=simulate(segment,p)
                all_tr.extend(t for t in tr if start<=t["entry_time"]<candles[end]["time"])
            m=metrics(all_tr,0.0)
            print(f"COST x{mult:g}: n={m['n']} win={m['win']*100:.1f}% "
                  f"avg={m['avg']*100:+.3f}% PF={m['pf']:.2f} "
                  f"compound={m['compound']*100:+.2f}%")
            if mult==1.0: base=m
            if mult==2.0: stress=m
    finally:
        bt.FEE_PER_SIDE,bt.SLIPPAGE_PER_SIDE=old_fee,old_slip
    if base["n"]>=60 and base["avg"]>0 and base["pf"]>1.10 and stress["avg"]>0:
        print("VERDICT: paper-trading candidate only; forward test required.")
    else:
        print("VERDICT: rejected; no live signals.")
if __name__=="__main__":
    run()
