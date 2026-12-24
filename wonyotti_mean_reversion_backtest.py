#!/usr/bin/env python3
"""Research-only approximation of Wonyotti-style mean reversion.

Not the trader's actual rules. Uses Binance USD-M historical klines,
closed-candle signals, next-hour-open entries, one position at a time,
no averaging down, 1x exposure, 4% hard stop, and 0.12% round-trip costs.
"""
import math
import time
from datetime import datetime, timezone

import requests

BASE = "https://fapi.binance.com/fapi/v1/klines"
SYMBOL = "BTCUSDT"
START = int(datetime(2020, 1, 1, tzinfo=timezone.utc).timestamp() * 1000)
END = int(datetime(2026, 12, 1, tzinfo=timezone.utc).timestamp() * 1000)
COST = 0.0012  # 0.12% round trip, deliberately not assuming free maker fills
STOP = 0.04
SESSION = requests.Session()
SESSION.headers.update({"User-Agent": "Robat-Wonyotti-Research/1.0"})


def fetch_klines(interval):
    out, start = [], START
    while start < END:
        r = SESSION.get(BASE, params={"symbol": SYMBOL, "interval": interval,
                                      "startTime": start, "endTime": END,
                                      "limit": 1500}, timeout=30)
        r.raise_for_status()
        batch = r.json()
        if not batch:
            break
        out.extend(batch)
        nxt = int(batch[-1][0]) + 1
        if nxt <= start:
            raise RuntimeError("Kline pagination did not advance")
        start = nxt
        if len(batch) < 1500:
            break
        time.sleep(0.08)
    # timestamp, open, high, low, close
    rows = [(int(x[0]), float(x[1]), float(x[2]), float(x[3]), float(x[4]))
            for x in out]
    print(f"DATA interval={interval} rows={len(rows)} first={rows[0][0]} last={rows[-1][0]}", flush=True)
    return rows


def ema(values, period):
    result = [None] * len(values)
    alpha = 2.0 / (period + 1.0)
    seed = None
    for i, v in enumerate(values):
        seed = v if seed is None else alpha * v + (1 - alpha) * seed
        if i >= period - 1:
            result[i] = seed
    return result


def rsi(values, period=14):
    out = [None] * len(values)
    if len(values) <= period:
        return out
    gains = [max(values[i] - values[i-1], 0.0) for i in range(1, len(values))]
    losses = [max(values[i-1] - values[i], 0.0) for i in range(1, len(values))]
    ag = sum(gains[:period]) / period
    al = sum(losses[:period]) / period
    out[period] = 100.0 if al == 0 else 100.0 - 100.0 / (1.0 + ag / al)
    for i in range(period + 1, len(values)):
        ag = (ag * (period - 1) + gains[i-1]) / period
        al = (al * (period - 1) + losses[i-1]) / period
        out[i] = 100.0 if al == 0 else 100.0 - 100.0 / (1.0 + ag / al)
    return out


def bollinger(values, period=20, mult=2.0):
    mid, upper, lower = [None]*len(values), [None]*len(values), [None]*len(values)
    for i in range(period - 1, len(values)):
        w = values[i-period+1:i+1]
        m = sum(w) / period
        sd = math.sqrt(sum((x-m)**2 for x in w) / period)
        mid[i], upper[i], lower[i] = m, m + mult*sd, m - mult*sd
    return mid, upper, lower


def build_signal_map(h4, h1):
    h1_close = [x[4] for x in h1]
    h1_ema = ema(h1_close, 20)
    h1_by_close = {x[0] + 3600000: (x[4], h1_ema[i])
                   for i, x in enumerate(h1) if h1_ema[i] is not None}
    c4 = [x[4] for x in h4]
    rr = rsi(c4, 14)
    mid, upper, lower = bollinger(c4, 20, 2.0)
    signals = {}
    for i, bar in enumerate(h4):
        close_time = bar[0] + 4*3600000
        hour = h1_by_close.get(close_time)
        if hour is None or rr[i] is None or mid[i] is None:
            continue
        hclose, hema = hour
        # Signal evaluated only after the 4h candle and matching 1h close.
        if bar[3] <= lower[i] and rr[i] < 40 and hclose > hema:
            signals[close_time] = ("LONG", mid[i])
        elif bar[2] >= upper[i] and rr[i] > 60 and hclose < hema:
            signals[close_time] = ("SHORT", mid[i])
    return signals


def run_backtest(h1, signals):
    equity, peak, max_dd = 1.0, 1.0, 0.0
    position = None
    trades = []
    for i, bar in enumerate(h1):
        ts, op, hi, lo, close = bar
        # Exit checks use the 1h candle after entry; stop wins if both touched.
        if position is not None and ts > position["entry_ts"]:
            side, entry, stop, entry_ts = (position[k] for k in ("side", "entry", "stop", "entry_ts"))
            exit_reason, exit_px = None, None
            if side == "LONG" and lo <= stop:
                exit_reason, exit_px = "STOP", stop
            elif side == "SHORT" and hi >= stop:
                exit_reason, exit_px = "STOP", stop
            # Mean-reversion exit: price reaches/crosses the latest completed 4h midline.
            sig = signals.get(ts)
            if exit_reason is None and sig is not None:
                target = sig[1]
                if (side == "LONG" and close >= target) or (side == "SHORT" and close <= target):
                    exit_reason, exit_px = "MID_BB", close
            if exit_reason:
                gross = (exit_px / entry - 1.0) if side == "LONG" else (entry / exit_px - 1.0)
                net = gross - COST
                equity *= (1.0 + net)  # 1x exposure, no compounding leverage
                trades.append((entry_ts, ts, side, net, exit_reason))
                position = None
                peak = max(peak, equity)
                max_dd = min(max_dd, equity / peak - 1.0)
        # New signal uses only completed 4h bar; enter at the next 1h bar open.
        if position is None and ts in signals and i > 0:
            side, _ = signals[ts]
            entry = op * (1.0002 if side == "LONG" else 0.9998)  # conservative entry slippage
            stop = entry * (1.0 - STOP) if side == "LONG" else entry * (1.0 + STOP)
            position = {"side": side, "entry": entry, "stop": stop, "entry_ts": ts}
    # Force-close remaining position at final close.
    if position is not None:
        side, entry = position["side"], position["entry"]
        px = h1[-1][4]
        gross = (px / entry - 1.0) if side == "LONG" else (entry / px - 1.0)
        net = gross - COST
        equity *= (1.0 + net)
        trades.append((position["entry_ts"], h1[-1][0], side, net, "END"))
        peak = max(peak, equity)
        max_dd = min(max_dd, equity / peak - 1.0)
    return trades, equity, max_dd


def summarize(label, trades, start, end):
    selected = [t for t in trades if start <= t[0] < end]
    if not selected:
        print(f"RESULT {label} trades=0")
        return
    wins = [t[3] for t in selected if t[3] > 0]
    losses = [t[3] for t in selected if t[3] <= 0]
    gross_profit = sum(wins)
    gross_loss = -sum(losses)
    pf = gross_profit / gross_loss if gross_loss else float("inf")
    eq, peak, dd = 1.0, 1.0, 0.0
    for t in selected:
        eq *= 1 + t[3]
        peak = max(peak, eq)
        dd = min(dd, eq/peak - 1)
    avg = sum(t[3] for t in selected) / len(selected)
    print(f"RESULT {label} trades={len(selected)} win_rate={100*len(wins)/len(selected):.2f}% PF={pf:.3f} net_return={100*(eq-1):.2f}% max_DD={100*dd:.2f}% avg_trade={100*avg:.3f}% long={sum(t[2]=='LONG' for t in selected)} short={sum(t[2]=='SHORT' for t in selected)}", flush=True)


def main():
    h4, h1 = fetch_klines("4h"), fetch_klines("1h")
    if len(h4) < 1000 or len(h1) < 4000:
        raise RuntimeError("Insufficient historical data")
    signals = build_signal_map(h4, h1)
    trades, equity, dd = run_backtest(h1, signals)
    print(f"TOTAL signals={len(signals)} trades={len(trades)} ending_equity={equity:.5f} max_DD={100*dd:.2f}%", flush=True)
    cuts = [
        ("TRAIN_2020_2023", int(datetime(2020,1,1,tzinfo=timezone.utc).timestamp()*1000), int(datetime(2024,1,1,tzinfo=timezone.utc).timestamp()*1000)),
        ("VALIDATION_2024", int(datetime(2024,1,1,tzinfo=timezone.utc).timestamp()*1000), int(datetime(2025,1,1,tzinfo=timezone.utc).timestamp()*1000)),
        ("OOS_2025_2026", int(datetime(2025,1,1,tzinfo=timezone.utc).timestamp()*1000), END),
    ]
    for label, start, end in cuts:
        summarize(label, trades, start, end)
    print("RULES: 4h BB(20,2) touch + RSI14 extreme (<40/>60) + aligned 1h EMA20; exit at completed 4h BB midline; 4% stop; one position only; 1x; no averaging down; 0.12% round-trip cost plus entry slippage. Approximation only, not the trader's actual discretionary strategy.", flush=True)


if __name__ == "__main__":
    main()
