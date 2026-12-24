import os
import time
from datetime import datetime, timezone

import whale_analyzer as detector

# Silence per-candle confirmation diagnostics during historical simulation.
detector.LOG_CONFIRMATION = False

DAYS = int(os.getenv("BACKTEST_DAYS", "180"))
LIMIT = 1000
# Set these to the actual KCEX account tier before relying on net results.
FEE_PER_SIDE = float(os.getenv("FEE_PER_SIDE", "0.0005"))
SLIPPAGE_PER_SIDE = float(os.getenv("SLIPPAGE_PER_SIDE", "0.0002"))
HORIZONS = (1, 2, 4, 8)  # 15, 30, 60, 120 minutes


def validate_accounting():
    global FEE_PER_SIDE, SLIPPAGE_PER_SIDE
    if not 0 <= FEE_PER_SIDE < 0.05:
        raise ValueError("FEE_PER_SIDE باید بین صفر و ۵٪ باشد")
    if not 0 <= SLIPPAGE_PER_SIDE < 0.05:
        raise ValueError("SLIPPAGE_PER_SIDE باید بین صفر و ۵٪ باشد")

    old_fee, old_slippage = FEE_PER_SIDE, SLIPPAGE_PER_SIDE
    try:
        FEE_PER_SIDE = 0.0
        SLIPPAGE_PER_SIDE = 0.0
        checks = (
            (net_return("LONG", 100.0, 101.0), 0.01, "long win"),
            (net_return("LONG", 100.0, 99.0), -0.01, "long loss"),
            (net_return("SHORT", 100.0, 99.0), 0.01, "short win"),
            (net_return("SHORT", 100.0, 101.0), -0.01, "short loss"),
        )
        for actual, expected, label in checks:
            if abs(actual - expected) > 1e-12:
                raise RuntimeError(f"آزمون محاسبه سود و زیان ناموفق: {label}")
    finally:
        FEE_PER_SIDE, SLIPPAGE_PER_SIDE = old_fee, old_slippage


def fetch_history(days=DAYS):
    end_ms = int(time.time() * 1000)
    start_ms = end_ms - days * 24 * 60 * 60 * 1000
    rows = []
    cursor = start_ms
    while cursor < end_ms:
        batch = detector.get_json(
            f"{detector.BINANCE_BASE}/api/v3/klines",
            {"symbol": detector.SYMBOL, "interval": "15m",
             "startTime": cursor, "endTime": end_ms, "limit": LIMIT},
        )
        if not batch:
            break
        rows.extend(batch)
        cursor = int(batch[-1][0]) + 15 * 60 * 1000
        if len(batch) < LIMIT:
            break
        time.sleep(0.15)

    now_ms = int(time.time() * 1000)
    unique = {}
    for row in rows:
        # Only fully closed candles are eligible.
        if int(row[6]) >= now_ms:
            continue
        unique[int(row[0])] = {
            "time": int(row[0]), "open": float(row[1]),
            "high": float(row[2]), "low": float(row[3]),
            "close": float(row[4]), "volume": float(row[5]),
            "taker_buy": float(row[9]),
        }
    ordered = [unique[k] for k in sorted(unique)]
    if len(ordered) >= 2:
        expected_ms = 15 * 60 * 1000
        gaps = [
            (ordered[i - 1]["time"], ordered[i]["time"])
            for i in range(1, len(ordered))
            if ordered[i]["time"] - ordered[i - 1]["time"] != expected_ms
        ]
        if gaps:
            first_gap = datetime.fromtimestamp(gaps[0][0] / 1000, timezone.utc)
            next_candle = datetime.fromtimestamp(gaps[0][1] / 1000, timezone.utc)
            raise RuntimeError(
                f"داده کندل ۱۵ دقیقه پیوسته نیست؛ شکاف بین {first_gap} و {next_candle}. "
                "برای جلوگیری از نتیجه گمراه‌کننده بک‌تست متوقف شد."
            )
    return ordered


def net_return(signal, raw_entry, raw_exit):
    # Entry/exit slippage is adverse on both sides.
    if signal == "LONG":
        entry = raw_entry * (1.0 + SLIPPAGE_PER_SIDE)
        exit_price = raw_exit * (1.0 - SLIPPAGE_PER_SIDE)
        gross = exit_price / entry - 1.0
    else:
        entry = raw_entry * (1.0 - SLIPPAGE_PER_SIDE)
        exit_price = raw_exit * (1.0 + SLIPPAGE_PER_SIDE)
        # Short PnL is profit divided by entry notional, not entry/exit - 1.
        gross = (entry - exit_price) / entry
    # Charge fees on both entry and exit notionals.
    fee_cost = FEE_PER_SIDE * (1.0 + exit_price / entry)
    return gross - fee_cost


def simulate(candles, horizon, min_score=3, min_gap=2, follow_through=False, allowed_side=None):
    state = detector.default_state()
    trades = []
    position = None
    pending_entry = None
    equity = 1.0
    peak_equity = 1.0
    max_drawdown = 0.0
    skipped_while_in_position = 0

    # Signal is computed using candle i only. Earliest possible fill is
    # the OPEN of candle i+1, never the close of the signal candle.
    for i in range(400, len(candles)):
        if position is not None and i == position["exit_index"]:
            raw_exit = candles[i]["close"]
            result = net_return(position["signal"], position["entry"], raw_exit)
            equity *= (1.0 + result)
            peak_equity = max(peak_equity, equity)
            drawdown = (peak_equity - equity) / peak_equity if peak_equity else 0.0
            max_drawdown = max(max_drawdown, drawdown)
            trades.append({
                "signal": position["signal"],
                "entry_time": position["entry_time"],
                "exit_time": candles[i]["time"],
                "entry": position["entry"],
                "exit": raw_exit,
                "net": result,
                "equity": equity,
            })
            position = None

        window = candles[max(0, i - 399):i + 1]
        analysis = detector.analyze_traps(window, min_score=min_score, min_gap=min_gap)
        candidate = analysis["candidate"]
        if allowed_side in ("LONG", "SHORT") and candidate != allowed_side:
            candidate = "WAIT"
        signal, changed = detector.confirm_signal(
            state, candidate, analysis["candle_time"]
        )

        if position is not None:
            if signal in ("LONG", "SHORT") and changed:
                skipped_while_in_position += 1
            continue

        # Optional research variant: after the original signal, require the
        # NEXT closed 15m candle to continue in that direction. If confirmed,
        # enter at the following candle open (no same-candle look-ahead).
        if follow_through and pending_entry is not None:
            pending = pending_entry
            pending_entry = None
            continued = (
                candles[i]["close"] > pending["reference_close"]
                if pending["signal"] == "LONG"
                else candles[i]["close"] < pending["reference_close"]
            )
            if continued:
                entry_index = i + 1
                exit_index = entry_index + horizon - 1
                if exit_index < len(candles):
                    position = {
                        "signal": pending["signal"],
                        "entry_index": entry_index,
                        "exit_index": exit_index,
                        "entry": candles[entry_index]["open"],
                        "entry_time": candles[entry_index]["time"],
                    }
            continue

        if signal not in ("LONG", "SHORT") or not changed:
            continue

        if follow_through:
            pending_entry = {
                "signal": signal,
                "reference_close": candles[i]["close"],
            }
            continue

        entry_index = i + 1
        exit_index = entry_index + horizon - 1
        if exit_index >= len(candles):
            continue

        position = {
            "signal": signal,
            "entry_index": entry_index,
            "exit_index": exit_index,
            "entry": candles[entry_index]["open"],
            "entry_time": candles[entry_index]["time"],
        }

    # Do not force-close an unfinished trade at the end of the data.
    return trades, max_drawdown, skipped_while_in_position


def report(candles, horizon, label='کل داده', min_score=3, min_gap=2, follow_through=False, allowed_side=None):
    trades, max_dd, skipped = simulate(candles, horizon, min_score=min_score, min_gap=min_gap, follow_through=follow_through, allowed_side=allowed_side)
    if not trades:
        print(f"{label} | {horizon * 15:>2}m | معامله کامل‌شده‌ای وجود ندارد")
        return

    wins = [t for t in trades if t["net"] > 0]
    losses = [t for t in trades if t["net"] <= 0]
    net_sum = sum(t["net"] for t in trades)
    avg_net = net_sum / len(trades)
    gross_wins = sum(t["net"] for t in wins)
    gross_losses = abs(sum(t["net"] for t in losses))
    profit_factor = gross_wins / gross_losses if gross_losses else float("inf")
    long_trades = [t for t in trades if t["signal"] == "LONG"]
    short_trades = [t for t in trades if t["signal"] == "SHORT"]
    compounded = trades[-1]["equity"] - 1.0

    def side_stats(items):
        if not items:
            return "بدون معامله"
        side_wins = sum(t["net"] > 0 for t in items)
        side_avg = sum(t["net"] for t in items) / len(items)
        side_total = 1.0
        for trade in items:
            side_total *= (1.0 + trade["net"])
        return (
            f"تعداد={len(items)}، برد={side_wins/len(items)*100:.1f}٪، "
            f"میانگین={side_avg*100:+.3f}٪، بازده مرکب={(side_total-1)*100:+.2f}٪"
        )

    print(
        f"{label} | {horizon * 15:>3}m | n={len(trades):4d} | "
        f"برد={len(wins)/len(trades)*100:5.1f}% | "
        f"میانگین خالص={avg_net*100:+.3f}% | "
        f"بازده مرکب={compounded*100:+.2f}% | "
        f"افت سرمایه={max_dd*100:.2f}% | PF={profit_factor:.2f} | "
        f"لانگ={len(long_trades)} شرت={len(short_trades)} | "
        f"سیگنال ازدست‌رفته حین معامله={skipped}"
    )
    print(f"  ├─ عملکرد لانگ: {side_stats(long_trades)}")
    print(f"  └─ عملکرد شرت: {side_stats(short_trades)}")



def validate_multitimeframe_trend():
    """Higher-timeframe regime uses complete 1h/4h bars only."""
    step = 15 * 60 * 1000
    four_hour_ms = 16 * step
    base_time = (1_700_000_000_000 // four_hour_ms) * four_hour_ms
    def make_series(up):
        result = []
        for i in range(400):
            close = 100.0 + (i * 0.1 if up else -i * 0.1)
            result.append({
                "time": base_time + i * step,
                "open": close - 0.02, "high": close + 0.05,
                "low": close - 0.05, "close": close,
                "volume": 10.0, "taker_buy": 5.0,
            })
        return result
    up = detector.get_higher_timeframe_trend(make_series(True))
    down = detector.get_higher_timeframe_trend(make_series(False))
    if up["direction"] != "UP" or down["direction"] != "DOWN":
        raise RuntimeError(f"آزمون روند چندبازه‌ای ناموفق: up={up}, down={down}")
    incomplete = make_series(True)[:-1]
    result = detector.get_higher_timeframe_trend(incomplete)
    if result["four_hour"] >= up["four_hour"]:
        raise RuntimeError("کندل ناقص نباید به روند ۴ساعته اضافه شود")
    print("آزمون روند ۱ساعته/۴ساعته: ۳ مورد موفق")


def validate_microstructure_book():
    """Incomplete depth must never be treated as buy/sell pressure."""
    price = 100.0
    complete = {
        "bids": [["99.8", "5"], ["99.4", "8"]],
        "asks": [["100.2", "4"], ["100.6", "7"]],
    }
    incomplete = {
        "bids": [["99.8", "5"], ["99.6", "8"]],
        "asks": [["100.2", "4"], ["100.4", "7"]],
    }
    imbalance = detector.calculate_book_imbalance(complete, price)
    if imbalance is None or not -1.0 <= imbalance <= 1.0:
        raise RuntimeError("آزمون دفتر سفارش کامل ناموفق")
    if detector.calculate_book_imbalance(incomplete, price) is not None:
        raise RuntimeError("دفتر سفارش ناقص نباید عدم‌تعادل معتبر تولید کند")
    if detector.calculate_book_imbalance({}, price) is not None:
        raise RuntimeError("دفتر سفارش خالی نباید عدم‌تعادل تولید کند")
    print("آزمون پوشش دفتر سفارش: ۳ مورد موفق")


def validate_intrabar_pressure():
    """Deterministic tests for 1m pressure alerts; no network calls."""
    original_get_json = detector.get_json
    candles = [{
        "time": i * 900000, "open": 100.0, "high": 101.0,
        "low": 99.0, "close": 100.0, "volume": 10.0,
        "taker_buy": 5.0,
    } for i in range(70)]
    analysis = {"prior_high": 110.0, "prior_low": 90.0}

    def kline_rows(base_5m=100.0, base_15m=100.0, forming_close=100.0):
        rows = [[0, "100", "101", "99", "100", "10", 0, "0", 0, "5"]
                for _ in range(20)]
        # closed_1m[-6] and closed_1m[-16] are the two reference closes.
        rows[13][4] = str(base_5m)
        rows[3][4] = str(base_15m)
        # This still-forming candle must be ignored, even if it is extreme.
        rows[-1][4] = str(forming_close)
        return rows

    cases = (
        ("افت سریع ۵ دقیقه", 100.0, kline_rows(100.5, 100.5, 50.0), "DOWN"),
        ("افت سریع ۱۵ دقیقه", 100.0, kline_rows(100.1, 100.7, 150.0), "DOWN"),
        ("رشد سریع ۵ دقیقه", 100.0, kline_rows(99.5, 99.5, 50.0), "UP"),
        ("رشد سریع ۱۵ دقیقه", 100.0, kline_rows(99.9, 99.3, 150.0), "UP"),
    )

    try:
        for label, price, rows, expected in cases:
            detector.get_json = lambda *args, _rows=rows, **kwargs: _rows
            result = detector.detect_intrabar_pressure(price, candles, analysis)
            if result["direction"] != expected:
                raise RuntimeError(
                    f"آزمون هشدار یک‌دقیقه‌ای ناموفق: {label}; "
                    f"expected={expected}, got={result['direction']}"
                )

        detector.get_json = lambda *args, **kwargs: [
            [0, "100", "101", "99", "100", "10", 0, "0", 0, "5"]
            for _ in range(20)
        ]
        quiet = detector.detect_intrabar_pressure(100.0, candles, analysis)
        if quiet["direction"] != "NONE":
            raise RuntimeError("کندل یک‌دقیقه‌ای در حال تشکیل نباید هشدار کاذب بسازد")

        def unavailable(*args, **kwargs):
            raise detector.requests.ConnectionError("simulated 1m outage")
        detector.get_json = unavailable
        fallback = detector.detect_intrabar_pressure(100.0, candles, analysis)
        if fallback["direction"] != "NONE":
            raise RuntimeError("fallback بدون داده نباید هشدار جهت‌دار بسازد")
    finally:
        detector.get_json = original_get_json

    print("آزمون‌های هشدار فشار ۱ دقیقه‌ای: ۶ مورد موفق")


def simulate_donchian(candles, lookback=20, stop_atr=1.5, reward_r=1.5, max_hold=16):
    """Research-only EMA-regime + Donchian breakout with ATR bracket exits.

    Signal uses closed candle i; entry is next candle open. If stop and target
    are both touched inside one candle, stop is conservatively assumed first.
    """
    trades = []
    position = None
    equity = 1.0
    peak = 1.0
    max_dd = 0.0
    for i in range(220, len(candles)):
        bar = candles[i]
        if position is not None:
            exit_price = None
            reason = None
            # Conservative gap handling and stop-first intrabar ordering.
            if position["side"] == "LONG":
                if bar["open"] <= position["stop"]:
                    exit_price, reason = bar["open"], "gap_stop"
                elif bar["low"] <= position["stop"]:
                    exit_price, reason = position["stop"], "stop"
                elif bar["high"] >= position["target"]:
                    exit_price, reason = position["target"], "target"
            else:
                if bar["open"] >= position["stop"]:
                    exit_price, reason = bar["open"], "gap_stop"
                elif bar["high"] >= position["stop"]:
                    exit_price, reason = position["stop"], "stop"
                elif bar["low"] <= position["target"]:
                    exit_price, reason = position["target"], "target"
            if exit_price is None and i >= position["exit_index"]:
                exit_price, reason = bar["close"], "time"
            if exit_price is not None:
                result = net_return(position["side"], position["entry"], exit_price)
                equity *= (1.0 + result)
                peak = max(peak, equity)
                max_dd = max(max_dd, (peak - equity) / peak if peak else 0.0)
                trades.append({
                    "signal": position["side"], "signal_time": position["signal_time"],
                    "entry_time": position["entry_time"], "exit_time": bar["time"],
                    "entry": position["entry"], "exit": exit_price, "net": result,
                    "equity": equity, "exit_reason": reason,
                })
                position = None
            if position is not None:
                continue

        # Indicators and breakout levels use data through the just-closed bar.
        closes = [c["close"] for c in candles[max(0, i - 259):i + 1]]
        fast = detector.ema(closes, 50)
        slow = detector.ema(closes, 200)
        if fast is None or slow is None:
            continue
        prior = candles[i - lookback:i]
        prior_high = max(c["high"] for c in prior)
        prior_low = min(c["low"] for c in prior)
        tr = []
        for j in range(i - 13, i + 1):
            c = candles[j]
            pc = candles[j - 1]["close"]
            tr.append(max(c["high"] - c["low"], abs(c["high"] - pc), abs(c["low"] - pc)))
        atr = sum(tr) / len(tr)
        if atr <= 0:
            continue
        side = None
        if fast > slow and bar["close"] > fast and bar["close"] > prior_high:
            side = "LONG"
        elif fast < slow and bar["close"] < fast and bar["close"] < prior_low:
            side = "SHORT"
        if side is None or i + 1 >= len(candles):
            continue
        entry = candles[i + 1]["open"]
        distance = atr * stop_atr
        if side == "LONG":
            stop, target = entry - distance, entry + distance * reward_r
        else:
            stop, target = entry + distance, entry - distance * reward_r
        position = {
            "side": side, "signal_time": bar["time"],
            "entry_time": candles[i + 1]["time"], "entry": entry,
            "stop": stop, "target": target,
            "exit_index": min(i + max_hold, len(candles) - 1),
        }

    return trades, max_dd


def donchian_stats(trades, max_dd):
    if not trades:
        return {"n": 0, "avg": -1.0, "win": 0.0, "pf": 0.0, "return": 0.0, "dd": max_dd}
    wins = [t["net"] for t in trades if t["net"] > 0]
    losses = [t["net"] for t in trades if t["net"] <= 0]
    avg = sum(t["net"] for t in trades) / len(trades)
    pf = sum(wins) / abs(sum(losses)) if losses and sum(losses) else float("inf")
    return {
        "n": len(trades), "avg": avg, "win": len(wins) / len(trades),
        "pf": pf, "return": trades[-1]["equity"] - 1.0, "dd": max_dd,
    }


def validate_donchian_engine():
    """Deterministic checks: no signal on flat data; fills never precede signal."""
    step = 15 * 60 * 1000
    flat = []
    rising = []
    for i in range(500):
        p = 100.0
        flat.append({
            "time": i * step, "open": p, "high": p + 0.03,
            "low": p - 0.03, "close": p, "volume": 10.0, "taker_buy": 5.0,
        })
        q = 100.0 + i * 0.1
        rising.append({
            "time": i * step, "open": q - 0.02, "high": q + 0.05,
            "low": q - 0.05, "close": q, "volume": 10.0, "taker_buy": 5.0,
        })
    no_trades, _ = simulate_donchian(flat)
    if no_trades:
        raise RuntimeError("بازار تخت نباید شکست روند معتبر تولید کند")
    trades, _ = simulate_donchian(rising)
    if not trades:
        raise RuntimeError("آزمون روند صعودی باید حداقل یک معامله پژوهشی بسازد")
    if any(t["entry_time"] <= t["signal_time"] for t in trades):
        raise RuntimeError("ورود نباید در همان کندل تولید سیگنال انجام شود")
    print("آزمون موتور شکست روند/حدضرر ATR: ۳ مورد موفق")




def ema_series(values, period):
    """Causal EMA series; each value uses only observations up to its index."""
    result = [None] * len(values)
    if len(values) < period:
        return result
    current = sum(values[:period]) / period
    result[period - 1] = current
    alpha = 2.0 / (period + 1.0)
    for i in range(period, len(values)):
        current = alpha * values[i] + (1.0 - alpha) * current
        result[i] = current
    return result


def simulate_trend_pullback(candles, stop_atr=1.6, reward_r=2.2, max_hold=32):
    """Fixed multi-timeframe trend + 15m pullback/reclaim system; research only."""
    from bisect import bisect_right

    if len(candles) < 700:
        return [], 0.0

    step = 15 * 60 * 1000
    hourly = detector.aggregate_closed_candles(candles, 4)
    four_hour = detector.aggregate_closed_candles(candles, 16)
    h1_times = [x["time"] for x in hourly]
    h4_times = [x["time"] for x in four_hour]
    h1_fast = ema_series([x["close"] for x in hourly], 20)
    h1_slow = ema_series([x["close"] for x in hourly], 50)
    h4_fast = ema_series([x["close"] for x in four_hour], 20)

    closes = [x["close"] for x in candles]
    ema20 = ema_series(closes, 20)
    ema50 = ema_series(closes, 50)
    atr = [None] * len(candles)
    rsi = [None] * len(candles)
    gains = [0.0] * len(candles)
    losses = [0.0] * len(candles)
    changes = [0.0] * len(candles)
    for i in range(1, len(candles)):
        changes[i] = closes[i] - closes[i - 1]
    for i in range(14, len(candles)):
        trs = []
        for j in range(i - 13, i + 1):
            prev_close = closes[j - 1]
            bar = candles[j]
            trs.append(max(bar["high"] - bar["low"],
                           abs(bar["high"] - prev_close),
                           abs(bar["low"] - prev_close)))
        atr[i] = sum(trs) / 14.0
        ups = sum(max(changes[j], 0.0) for j in range(i - 13, i + 1))
        dns = sum(max(-changes[j], 0.0) for j in range(i - 13, i + 1))
        rsi[i] = 100.0 if dns == 0 else 100.0 - 100.0 / (1.0 + ups / dns)

    trades = []
    position = None
    equity = 1.0
    peak = 1.0
    max_dd = 0.0
    cooldown_until = -1

    # Start after enough 4h/1h history for stable regime indicators.
    for i in range(500, len(candles) - 1):
        bar = candles[i]
        if position is not None:
            exit_price = None
            reason = None
            if position["side"] == "LONG":
                if bar["open"] <= position["stop"]:
                    exit_price, reason = bar["open"], "gap_stop"
                elif bar["low"] <= position["stop"]:
                    exit_price, reason = position["stop"], "stop"
                elif bar["open"] >= position["target"]:
                    exit_price, reason = bar["open"], "gap_target"
                elif bar["high"] >= position["target"]:
                    exit_price, reason = position["target"], "target"
            else:
                if bar["open"] >= position["stop"]:
                    exit_price, reason = bar["open"], "gap_stop"
                elif bar["high"] >= position["stop"]:
                    exit_price, reason = position["stop"], "stop"
                elif bar["open"] <= position["target"]:
                    exit_price, reason = bar["open"], "gap_target"
                elif bar["low"] <= position["target"]:
                    exit_price, reason = position["target"], "target"
            if exit_price is None and i >= position["exit_index"]:
                exit_price, reason = bar["close"], "time"
            if exit_price is not None:
                result = net_return(position["side"], position["entry"], exit_price)
                equity *= (1.0 + result)
                peak = max(peak, equity)
                max_dd = max(max_dd, (peak - equity) / peak if peak else 0.0)
                trades.append({
                    "signal": position["side"],
                    "signal_time": position["signal_time"],
                    "entry_time": position["entry_time"],
                    "exit_time": bar["time"],
                    "entry": position["entry"],
                    "exit": exit_price,
                    "net": result,
                    "equity": equity,
                    "exit_reason": reason,
                })
                position = None
                cooldown_until = i + 4
            if position is not None:
                continue

        if i <= cooldown_until or ema20[i] is None or ema50[i] is None or atr[i] is None or rsi[i] is None or atr[i] <= 0:
            continue

        # A higher-timeframe candle is usable only if it had fully closed by
        # the close of this 15m signal candle. No partial 1h/4h bar is read.
        signal_close_ms = bar["time"] + step
        h1_idx = bisect_right(h1_times, signal_close_ms - 60 * 60 * 1000) - 1
        h4_idx = bisect_right(h4_times, signal_close_ms - 4 * 60 * 60 * 1000) - 1
        if h1_idx < 0 or h4_idx < 0 or h1_fast[h1_idx] is None or h1_slow[h1_idx] is None or h4_fast[h4_idx] is None:
            continue

        up_regime = (
            h1_fast[h1_idx] > h1_slow[h1_idx]
            and four_hour[h4_idx]["close"] > h4_fast[h4_idx]
            and ema20[i] > ema50[i]
        )
        down_regime = (
            h1_fast[h1_idx] < h1_slow[h1_idx]
            and four_hour[h4_idx]["close"] < h4_fast[h4_idx]
            and ema20[i] < ema50[i]
        )
        if not up_regime and not down_regime:
            continue

        # Pullback must have occurred in one of the previous four CLOSED bars.
        touched_long = any(
            candles[j]["low"] <= ema20[j] + 0.25 * atr[j]
            and candles[j]["close"] > ema50[j]
            for j in range(i - 4, i)
            if j >= 50 and ema20[j] is not None and atr[j] is not None
        )
        touched_short = any(
            candles[j]["high"] >= ema20[j] - 0.25 * atr[j]
            and candles[j]["close"] < ema50[j]
            for j in range(i - 4, i)
            if j >= 50 and ema20[j] is not None and atr[j] is not None
        )

        side = None
        if up_regime and touched_long and bar["close"] > bar["open"] and bar["close"] > candles[i - 1]["high"] and 50 <= rsi[i] <= 70:
            side = "LONG"
        elif down_regime and touched_short and bar["close"] < bar["open"] and bar["close"] < candles[i - 1]["low"] and 30 <= rsi[i] <= 50:
            side = "SHORT"
        if side is None:
            continue

        entry_index = i + 1
        entry = candles[entry_index]["open"]
        distance = atr[i] * stop_atr
        if entry <= 0 or distance <= 0:
            continue
        if side == "LONG":
            stop, target = entry - distance, entry + distance * reward_r
        else:
            stop, target = entry + distance, entry - distance * reward_r
        if stop <= 0 or target <= 0:
            continue
        position = {
            "side": side,
            "signal_time": bar["time"],
            "entry_time": candles[entry_index]["time"],
            "entry": entry,
            "stop": stop,
            "target": target,
            "exit_index": min(entry_index + max_hold - 1, len(candles) - 1),
        }

    return trades, max_dd


def validate_trend_pullback_engine():
    """Deterministic checks for flat-market rejection and next-bar execution."""
    step = 15 * 60 * 1000
    flat = []
    rising = []
    for i in range(1600):
        p = 100.0
        flat.append({
            "time": i * step, "open": p, "high": p + 0.03,
            "low": p - 0.03, "close": p, "volume": 10.0, "taker_buy": 5.0,
        })
        q = 100.0 + i * 0.025
        # A short controlled pullback followed by a bullish reclaim.
        if 1100 <= i <= 1103:
            q -= (i - 1099) * 0.18
        elif i == 1104:
            q += 0.45
        rising.append({
            "time": i * step, "open": q - 0.015, "high": q + 0.025,
            "low": q - (0.22 if 1100 <= i <= 1103 else 0.025),
            "close": q, "volume": 10.0, "taker_buy": 5.0,
        })
    no_trades, _ = simulate_trend_pullback(flat)
    if no_trades:
        raise RuntimeError("بازار تخت نباید استراتژی پول‌بک روندی را فعال کند")
    trades, _ = simulate_trend_pullback(rising)
    if any(t["entry_time"] <= t["signal_time"] for t in trades):
        raise RuntimeError("ورود استراتژی پول‌بک نباید قبل یا هم‌زمان با کندل سیگنال باشد")
    print(f"آزمون استراتژی روند/پول‌بک: بازار تخت رد شد؛ معاملات مصنوعی={len(trades)}")


def research_trend_pullback(candles):
    """Walk-forward tune exits on training data only, then evaluate untouched next windows."""
    print("--- پول‌بک روندی: انتخاب حدضرر/حدسود/زمان نگهداری فقط از آموزش ---")
    folds = ((0.55, 0.70), (0.70, 0.85), (0.85, 1.00))
    grid = [
        (stop, reward, hold)
        for stop in (1.4, 1.8)
        for reward in (1.8, 2.4)
        for hold in (24, 40)
    ]
    all_oos = []
    for fold_no, (train_fraction, test_fraction) in enumerate(folds, 1):
        split = int(len(candles) * train_fraction)
        end = int(len(candles) * test_fraction)
        train = candles[:split]
        test_start = max(0, split - 600)
        test = candles[test_start:end]
        candidates = []
        print(f"--- بخش {fold_no}: آموزش تا {train_fraction*100:.0f}٪؛ آزمون بعدی ---")
        for stop, reward, hold in grid:
            trades, _ = simulate_trend_pullback(
                train, stop_atr=stop, reward_r=reward, max_hold=hold
            )
            if len(trades) < 25:
                continue
            wins = [t["net"] for t in trades if t["net"] > 0]
            losses = [t["net"] for t in trades if t["net"] <= 0]
            avg = sum(t["net"] for t in trades) / len(trades)
            pf = sum(wins) / abs(sum(losses)) if losses and sum(losses) else float("inf")
            if avg > 0 and pf > 1.10:
                candidates.append((avg, pf, (stop, reward, hold), len(trades)))
        if not candidates:
            print("هیچ تنظیم خروجی در آموزش امید ریاضی مثبت، PF بالای 1.10 و حداقل ۲۵ معامله نداشت؛ این بخش رد شد.")
            continue
        _, _, params, train_n = max(candidates, key=lambda x: (x[0], x[1]))
        test_trades, _ = simulate_trend_pullback(
            test, stop_atr=params[0], reward_r=params[1], max_hold=params[2]
        )
        test_trades = [t for t in test_trades if t["signal_time"] >= candles[split]["time"]]
        if test_trades:
            wins = [t["net"] for t in test_trades if t["net"] > 0]
            losses = [t["net"] for t in test_trades if t["net"] <= 0]
            avg = sum(t["net"] for t in test_trades) / len(test_trades)
            pf = sum(wins) / abs(sum(losses)) if losses and sum(losses) else float("inf")
            eq = peak = 1.0
            dd = 0.0
            for trade in test_trades:
                eq *= 1.0 + trade["net"]
                peak = max(peak, eq)
                dd = max(dd, (peak - eq) / peak if peak else 0.0)
            print(
                f"آزمون مستقل {fold_no}: SL={params[0]}ATR TP={params[1]}R نگهداری={params[2]} کندل | "
                f"آموزش n={train_n} | آزمون n={len(test_trades)} برد={len(wins)/len(test_trades)*100:.1f}% "
                f"میانگین={avg*100:+.3f}% مرکب={(eq-1)*100:+.2f}% افت={dd*100:.2f}% PF={pf:.2f}"
            )
            all_oos.extend(test_trades)
        else:
            print(f"بخش {fold_no}: تنظیم آموزش پیدا شد اما در آزمون معامله‌ای ایجاد نشد.")
    if not all_oos:
        print("حکم: هیچ تنظیمی در آموزش شرایط لازم را نداشت؛ استراتژی رد شد.")
        return
    wins = [t["net"] for t in all_oos if t["net"] > 0]
    losses = [t["net"] for t in all_oos if t["net"] <= 0]
    avg = sum(t["net"] for t in all_oos) / len(all_oos)
    pf = sum(wins) / abs(sum(losses)) if losses and sum(losses) else float("inf")
    eq = peak = 1.0
    dd = 0.0
    for trade in all_oos:
        eq *= 1.0 + trade["net"]
        peak = max(peak, eq)
        dd = max(dd, (peak - eq) / peak if peak else 0.0)
    print(
        f"تجمیع آزمون‌های مستقل: n={len(all_oos)} برد={len(wins)/len(all_oos)*100:.1f}% "
        f"میانگین خالص={avg*100:+.3f}% مرکب={(eq-1)*100:+.2f}% افت={dd*100:.2f}% PF={pf:.2f}"
    )
    if len(all_oos) >= 60 and avg > 0 and pf > 1.10:
        print("حکم: فقط نامزد paper trading؛ اجرای زنده همچنان نیازمند آزمون هزینه واقعی است.")
    else:
        print("حکم: پول‌بک روندی با تنظیم خروج بهینه‌شده نیز تأیید نشد؛ قفل سیگنال زنده بسته می‌ماند.")

def research_donchian(candles):
    """Expanding walk-forward validation; never select a negative training edge."""
    grid = [
        (lookback, stop, reward, hold)
        for lookback in (20, 40)
        for stop in (1.5, 2.0)
        for reward in (1.5, 2.0)
        for hold in (8, 16)
    ]
    folds = (0.55, 0.70, 0.85)
    print("--- پژوهش walk-forward: سه آزمون زمانی جدا و بدون انتخاب روی آزمون ---")
    all_oos = []
    for fold_no, fraction in enumerate(folds, 1):
        split = int(len(candles) * fraction)
        end = int(len(candles) * (folds[fold_no] if fold_no < len(folds) else 1.0))
        train = candles[:split]
        # 220 prior candles are warm-up only; simulate starts at the split.
        test = candles[max(0, split - 220):end]
        candidates = []
        print(f"--- بخش {fold_no}: آموزش تا {fraction*100:.0f}٪؛ آزمون بعدی ---")
        for params in grid:
            trades, dd = simulate_donchian(train, *params)
            stats = donchian_stats(trades, dd)
            # Do not choose the least-bad losing configuration.
            if stats["n"] >= 30 and stats["avg"] > 0 and stats["pf"] > 1.10:
                candidates.append((stats["avg"], params, stats))
        if not candidates:
            print("هیچ تنظیمی در داده آموزشی هم‌زمان میانگین مثبت، PF بالای 1.10 و حداقل ۳۰ معامله نداشت؛ این بخش رد شد.")
            continue
        _, best_params, train_stats = max(candidates, key=lambda x: x[0])
        test_trades, test_dd = simulate_donchian(test, *best_params)
        if test_trades and any(t["signal_time"] < candles[split]["time"] for t in test_trades):
            raise RuntimeError("نشت داده: معامله‌ای پیش از شروع بازه آزمون ثبت شده است")
        test_stats = donchian_stats(test_trades, test_dd)
        print(
            f"تنظیم انتخاب‌شده فقط از آموزش: L={best_params[0]} "
            f"SL={best_params[1]}R TP={best_params[2]}R H={best_params[3]} | "
            f"آموزش n={train_stats['n']} میانگین={train_stats['avg']*100:+.3f}% PF={train_stats['pf']:.2f}"
        )
        print(
            f"آزمون مستقل بخش {fold_no}: n={test_stats['n']} "
            f"برد={test_stats['win']*100:.1f}% میانگین خالص={test_stats['avg']*100:+.3f}% "
            f"بازده مرکب={test_stats['return']*100:+.2f}% "
            f"افت سرمایه={test_stats['dd']*100:.2f}% PF={test_stats['pf']:.2f}"
        )
        all_oos.extend(test_trades)
    if not all_oos:
        print("حکم نهایی: هیچ تنظیمی حتی در آموزش شرایط اولیه را نداشت؛ ورود زنده ممنوع می‌ماند.")
        return
    compounded = 1.0
    peak = 1.0
    combined_dd = 0.0
    for trade in all_oos:
        compounded *= (1.0 + trade["net"])
        peak = max(peak, compounded)
        combined_dd = max(combined_dd, (peak - compounded) / peak if peak else 0.0)
    wins = [trade["net"] for trade in all_oos if trade["net"] > 0]
    losses = [trade["net"] for trade in all_oos if trade["net"] <= 0]
    total = {
        "n": len(all_oos),
        "avg": sum(trade["net"] for trade in all_oos) / len(all_oos),
        "win": len(wins) / len(all_oos),
        "pf": sum(wins) / abs(sum(losses)) if losses and sum(losses) else float("inf"),
        "return": compounded - 1.0,
        "dd": combined_dd,
    }
    print(
        f"تجمیع معاملات خارج از نمونه: n={total['n']} برد={total['win']*100:.1f}% "
        f"میانگین خالص={total['avg']*100:+.3f}% بازده مرکب={total['return']*100:+.2f}% "
        f"افت سرمایه={total['dd']*100:.2f}% PF={total['pf']:.2f}"
    )
    if total["n"] < 60 or total["avg"] <= 0 or total["pf"] <= 1.10:
        print("حکم پژوهش: استراتژی تأیید نشد؛ قفل سیگنال زنده بسته بماند.")
    else:
        print("حکم پژوهش: نامزد paper trading؛ هنوز مجوز معامله زنده نیست.")



def _trade_metrics(trades):
    if not trades:
        return {"n": 0, "win": 0.0, "avg": 0.0, "pf": 0.0, "compound": 0.0, "dd": 0.0, "max_loss_streak": 0}
    returns = [float(t["net"]) for t in trades]
    wins = [x for x in returns if x > 0]
    losses = [x for x in returns if x <= 0]
    equity = peak = 1.0
    dd = 0.0
    streak = max_streak = 0
    for value in returns:
        equity *= max(0.0, 1.0 + value)
        peak = max(peak, equity)
        dd = max(dd, (peak - equity) / peak if peak else 0.0)
        streak = streak + 1 if value <= 0 else 0
        max_streak = max(max_streak, streak)
    return {
        "n": len(returns),
        "win": len(wins) / len(returns),
        "avg": sum(returns) / len(returns),
        "pf": sum(wins) / abs(sum(losses)) if losses and sum(losses) else float("inf") if wins else 0.0,
        "compound": equity - 1.0,
        "dd": dd,
        "max_loss_streak": max_streak,
    }


def _bootstrap_mean_ci(returns, iterations=1200, block_size=5):
    """Deterministic circular block bootstrap; returns percentile 95% CI."""
    if len(returns) < 20:
        return None
    import random
    rng = random.Random(20261225)
    n = len(returns)
    estimates = []
    for _ in range(iterations):
        sample = []
        while len(sample) < n:
            start = rng.randrange(n)
            for offset in range(block_size):
                sample.append(returns[(start + offset) % n])
                if len(sample) >= n:
                    break
        estimates.append(sum(sample) / n)
    estimates.sort()
    return estimates[int(0.025 * (iterations - 1))], estimates[int(0.975 * (iterations - 1))]


def research_robustness(candles):
    """Stress costs, market regimes, calendar slices and walk-forward stability."""
    print("--- آزمون جامع پایداری: هزینه، جهت، رژیم بازار، ماهانه و bootstrap ---")
    global FEE_PER_SIDE, SLIPPAGE_PER_SIDE
    original_fee, original_slippage = FEE_PER_SIDE, SLIPPAGE_PER_SIDE
    scenarios = (
        ("هزینه پایه", original_fee, original_slippage),
        ("هزینه ۱.۵ برابر", original_fee * 1.5, original_slippage * 1.5),
        ("هزینه ۲ برابر", original_fee * 2.0, original_slippage * 2.0),
        ("هزینه ۳ برابر", original_fee * 3.0, original_slippage * 3.0),
    )
    try:
        for label, fee, slip in scenarios:
            FEE_PER_SIDE, SLIPPAGE_PER_SIDE = fee, slip
            trades, _, _ = simulate(candles, 4)
            m = _trade_metrics(trades)
            print(
                f"{label}: fee/side={fee*100:.3f}% slip/side={slip*100:.3f}% | "
                f"n={m['n']} برد={m['win']*100:.1f}% میانگین={m['avg']*100:+.3f}% "
                f"مرکب={m['compound']*100:+.2f}% DD={m['dd']*100:.2f}% PF={m['pf']:.2f}"
            )
            for side in ("LONG", "SHORT"):
                sm = _trade_metrics([t for t in trades if t["signal"] == side])
                print(f"  {side}: n={sm['n']} میانگین={sm['avg']*100:+.3f}% PF={sm['pf']:.2f}")

        FEE_PER_SIDE, SLIPPAGE_PER_SIDE = original_fee, original_slippage
        base_trades, _, _ = simulate(candles, 4)
        # Classify each entry using only the 15m history available at that time.
        closes = [c["close"] for c in candles]
        ema200 = [None] * len(closes)
        if len(closes) >= 200:
            alpha = 2.0 / 201.0
            value = sum(closes[:200]) / 200.0
            ema200[199] = value
            for k in range(200, len(closes)):
                value = alpha * closes[k] + (1.0 - alpha) * value
                ema200[k] = value
        index_by_time = {c["time"]: i for i, c in enumerate(candles)}
        buckets = {"روند صعودی": [], "روند نزولی": [], "خنثی/نامشخص": []}
        monthly = {}
        for trade in base_trades:
            idx = index_by_time.get(trade["entry_time"])
            if idx is not None and idx >= 220 and ema200[idx] is not None and ema200[idx - 20] is not None:
                slope = ema200[idx] - ema200[idx - 20]
                if closes[idx] > ema200[idx] and slope > 0:
                    regime = "روند صعودی"
                elif closes[idx] < ema200[idx] and slope < 0:
                    regime = "روند نزولی"
                else:
                    regime = "خنثی/نامشخص"
            else:
                regime = "خنثی/نامشخص"
            buckets[regime].append(trade)
            month = datetime.fromtimestamp(trade["entry_time"] / 1000, timezone.utc).strftime("%Y-%m")
            monthly.setdefault(month, []).append(trade)

        print("--- تفکیک رژیم بازار (EMA200 و شیب ۲۰ کندلی؛ صرفاً برچسب تشخیصی) ---")
        for label, items in buckets.items():
            m = _trade_metrics(items)
            print(f"{label}: n={m['n']} برد={m['win']*100:.1f}% میانگین={m['avg']*100:+.3f}% PF={m['pf']:.2f}")
        print("--- عملکرد ماهانه ---")
        for month in sorted(monthly):
            m = _trade_metrics(monthly[month])
            print(f"{month}: n={m['n']} میانگین={m['avg']*100:+.3f}% مرکب={m['compound']*100:+.2f}% PF={m['pf']:.2f} DD={m['dd']*100:.2f}%")

        returns = [t["net"] for t in base_trades]
        ci = _bootstrap_mean_ci(returns)
        if ci:
            print(f"Bootstrap بلوکی ۹۵٪ میانگین بازده هر معامله: [{ci[0]*100:+.3f}%, {ci[1]*100:+.3f}%] | تکرار=۱۲۰۰، بلوک=۵ معامله")
            if ci[0] <= 0:
                print("هشدار آماری: کران پایین بازه اطمینان مثبت نیست؛ برتری آماری اثبات نشده.")
        else:
            print("Bootstrap انجام نشد: تعداد معاملات کمتر از ۲۰ است.")

        print("--- walk-forward سه‌مرحله‌ای برای آستانه‌های سیگنال؛ انتخاب فقط در آموزش ---")
        folds = ((0.55, 0.70), (0.70, 0.85), (0.85, 1.00))
        grid = ((3, 2), (4, 2), (4, 3), (5, 2), (5, 3), (6, 3))
        all_oos = []
        for fold_no, (train_frac, test_frac) in enumerate(folds, 1):
            split = int(len(candles) * train_frac)
            end = int(len(candles) * test_frac)
            train = candles[:split]
            test = candles[max(0, split - 400):end]
            candidates = []
            for score, gap in grid:
                tr, _, _ = simulate(train, 4, min_score=score, min_gap=gap)
                stats = _trade_metrics(tr)
                if stats["n"] >= 30 and stats["avg"] > 0 and stats["pf"] > 1.10:
                    candidates.append((stats["avg"], score, gap, stats))
            if not candidates:
                print(f"بخش {fold_no}: هیچ آستانه‌ای در آموزش معیار مثبت و PF>1.10 نگرفت؛ رد شد.")
                continue
            _, score, gap, train_stats = max(candidates, key=lambda x: x[0])
            oos, _, _ = simulate(test, 4, min_score=score, min_gap=gap)
            split_time = candles[split]["time"]
            oos = [t for t in oos if t["entry_time"] >= split_time]
            stats = _trade_metrics(oos)
            print(
                f"بخش {fold_no}: آستانه {score}/{gap} | آموزش n={train_stats['n']} "
                f"میانگین={train_stats['avg']*100:+.3f}% PF={train_stats['pf']:.2f} | "
                f"آزمون n={stats['n']} میانگین={stats['avg']*100:+.3f}% "
                f"مرکب={stats['compound']*100:+.2f}% DD={stats['dd']*100:.2f}% PF={stats['pf']:.2f}"
            )
            all_oos.extend(oos)
        combined = _trade_metrics(all_oos)
        print(
            f"تجمیع walk-forward خارج از نمونه: n={combined['n']} "
            f"میانگین={combined['avg']*100:+.3f}% مرکب={combined['compound']*100:+.2f}% "
            f"DD={combined['dd']*100:.2f}% PF={combined['pf']:.2f}"
        )
        if combined["n"] < 60 or combined["avg"] <= 0 or combined["pf"] <= 1.10:
            print("حکم آزمون جامع: استراتژی تأیید نشد؛ سیگنال زنده قفل بماند.")
        else:
            ci_oos = _bootstrap_mean_ci([t["net"] for t in all_oos])
            if ci_oos and ci_oos[0] > 0:
                print("حکم آزمون جامع: نامزد paper trading؛ هنوز مجوز معامله زنده نیست.")
            else:
                print("حکم آزمون جامع: میانگین مثبت است اما اطمینان آماری کافی نیست؛ فقط پژوهشی.")
    finally:
        FEE_PER_SIDE, SLIPPAGE_PER_SIDE = original_fee, original_slippage



def _ema_series(values, period):
    out = [None] * len(values)
    if len(values) < period:
        return out
    alpha = 2.0 / (period + 1.0)
    value = sum(values[:period]) / period
    out[period - 1] = value
    for i in range(period, len(values)):
        value = alpha * values[i] + (1.0 - alpha) * value
        out[i] = value
    return out


def _rsi_series(values, period=14):
    out = [None] * len(values)
    if len(values) <= period:
        return out
    gains = [max(values[i] - values[i - 1], 0.0) for i in range(1, len(values))]
    losses = [max(values[i - 1] - values[i], 0.0) for i in range(1, len(values))]
    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period
    def calc(g, l):
        if l == 0:
            return 100.0 if g > 0 else 50.0
        rs = g / l
        return 100.0 - 100.0 / (1.0 + rs)
    out[period] = calc(avg_gain, avg_loss)
    for i in range(period + 1, len(values)):
        avg_gain = (avg_gain * (period - 1) + gains[i - 1]) / period
        avg_loss = (avg_loss * (period - 1) + losses[i - 1]) / period
        out[i] = calc(avg_gain, avg_loss)
    return out


def _atr_series(candles, period=14):
    out = [None] * len(candles)
    trs = []
    for i, c in enumerate(candles):
        prev = candles[i - 1]["close"] if i else c["close"]
        trs.append(max(c["high"] - c["low"], abs(c["high"] - prev), abs(c["low"] - prev)))
    if len(trs) <= period:
        return out
    value = sum(trs[1:period + 1]) / period
    out[period] = value
    for i in range(period + 1, len(trs)):
        value = (value * (period - 1) + trs[i]) / period
        out[i] = value
    return out


def _strategy_signal(kind, i, candles, indicators, params):
    close = candles[i]["close"]
    prev = candles[i - 1]["close"]
    ema_fast, ema_slow, rsi, atr, sma, std = indicators
    if atr[i] is None or atr[i] <= 0 or rsi[i] is None or ema_slow[i] is None:
        return None
    side = None
    if kind == "trend_pullback":
        if ema_fast[i] > ema_slow[i] and close > ema_fast[i] and prev <= ema_fast[i - 1] and 48 <= rsi[i] <= 68:
            side = "LONG"
        elif ema_fast[i] < ema_slow[i] and close < ema_fast[i] and prev >= ema_fast[i - 1] and 32 <= rsi[i] <= 52:
            side = "SHORT"
    elif kind == "donchian":
        lookback = params["lookback"]
        if i <= lookback:
            return None
        upper = max(x["high"] for x in candles[i - lookback:i])
        lower = min(x["low"] for x in candles[i - lookback:i])
        if close > upper and ema_fast[i] > ema_slow[i]:
            side = "LONG"
        elif close < lower and ema_fast[i] < ema_slow[i]:
            side = "SHORT"
    elif kind == "mean_reversion":
        if sma[i] is None or std[i] is None or std[i] <= 0:
            return None
        z = (close - sma[i]) / std[i]
        if z <= -params["z"] and rsi[i] <= params["rsi_low"] and abs(ema_fast[i] - ema_slow[i]) / close < 0.012:
            side = "LONG"
        elif z >= params["z"] and rsi[i] >= params["rsi_high"] and abs(ema_fast[i] - ema_slow[i]) / close < 0.012:
            side = "SHORT"
    elif kind == "momentum":
        lookback = params["lookback"]
        if i <= lookback:
            return None
        move = close / candles[i - lookback]["close"] - 1.0
        if move >= params["move"] and ema_fast[i] > ema_slow[i] and rsi[i] < 78:
            side = "LONG"
        elif move <= -params["move"] and ema_fast[i] < ema_slow[i] and rsi[i] > 22:
            side = "SHORT"
    elif kind == "volatility_breakout":
        if i < 20:
            return None
        upper = max(x["high"] for x in candles[i - 20:i])
        lower = min(x["low"] for x in candles[i - 20:i])
        avg_vol = sum(x["volume"] for x in candles[i - 20:i]) / 20.0
        vol_ratio = candles[i]["volume"] / avg_vol if avg_vol else 0.0
        if close > upper and vol_ratio >= params["vol"] and ema_fast[i] > ema_slow[i]:
            side = "LONG"
        elif close < lower and vol_ratio >= params["vol"] and ema_fast[i] < ema_slow[i]:
            side = "SHORT"
    return side


def simulate_strategy_family(candles, kind, params):
    """Causal bar-close signal, next-open entry, ATR bracket, conservative stop-first."""
    closes = [x["close"] for x in candles]
    highs = [x["high"] for x in candles]
    lows = [x["low"] for x in candles]
    fast = _ema_series(closes, params.get("fast", 20))
    slow = _ema_series(closes, params.get("slow", 50))
    rsi = _rsi_series(closes, params.get("rsi_period", 14))
    atr = _atr_series(candles, 14)
    mean_period = params.get("mean_period", 30)
    sma, std = [None] * len(candles), [None] * len(candles)
    for i in range(mean_period - 1, len(candles)):
        window = closes[i - mean_period + 1:i + 1]
        avg = sum(window) / mean_period
        sma[i] = avg
        std[i] = (sum((x - avg) ** 2 for x in window) / mean_period) ** 0.5
    indicators = (fast, slow, rsi, atr, sma, std)
    trades = []
    i = max(params.get("slow", 50), mean_period, 25) + 2
    while i < len(candles) - 2:
        side = _strategy_signal(kind, i, candles, indicators, params)
        if side is None or atr[i] is None:
            i += 1
            continue
        entry_i = i + 1
        entry = candles[entry_i]["open"]
        risk = atr[i] * params["stop"]
        if risk <= 0 or entry <= 0:
            i += 1
            continue
        if side == "LONG":
            stop, target = entry - risk, entry + risk * params["rr"]
        else:
            stop, target = entry + risk, entry - risk * params["rr"]
        exit_i = min(len(candles) - 1, entry_i + params["hold"])
        exit_price, reason = candles[exit_i]["close"], "time"
        actual_exit_i = exit_i
        for k in range(entry_i, exit_i + 1):
            bar = candles[k]
            if side == "LONG":
                hit_stop, hit_target = bar["low"] <= stop, bar["high"] >= target
            else:
                hit_stop, hit_target = bar["high"] >= stop, bar["low"] <= target
            if hit_stop:
                exit_price, reason, actual_exit_i = stop, "stop", k
                break
            if hit_target:
                exit_price, reason, actual_exit_i = target, "target", k
                break
        net = net_return(side, entry, exit_price)
        slipped_entry = entry * (1.0 + SLIPPAGE_PER_SIDE) if side == "LONG" else entry * (1.0 - SLIPPAGE_PER_SIDE)
        slipped_exit = exit_price * (1.0 - SLIPPAGE_PER_SIDE) if side == "LONG" else exit_price * (1.0 + SLIPPAGE_PER_SIDE)
        gross_after_slippage = (slipped_exit / slipped_entry - 1.0) if side == "LONG" else ((slipped_entry - slipped_exit) / slipped_entry)
        fee_paid = FEE_PER_SIDE * (1.0 + slipped_exit / slipped_entry)
        trades.append({
            "signal": side, "entry_time": candles[entry_i]["time"],
            "exit_time": candles[actual_exit_i]["time"], "net": net,
            "gross_after_slippage": gross_after_slippage, "fee_paid": fee_paid,
            "reason": reason, "kind": kind,
        })
        i = actual_exit_i + 1
    return trades


def research_strategy_zoo(candles):
    """Compare distinct strategy families using strictly chronological train/test folds."""
    print("--- آزمایشگاه استراتژی‌ها: پنج خانواده مستقل، انتخاب فقط با داده گذشته ---")
    families = {
        "trend_pullback": [
            {"fast": 20, "slow": 50, "stop": 1.5, "rr": 2.0, "hold": 24},
            {"fast": 9, "slow": 35, "stop": 1.8, "rr": 2.2, "hold": 32},
            {"fast": 20, "slow": 100, "stop": 2.0, "rr": 2.5, "hold": 40},
        ],
        "donchian": [
            {"fast": 20, "slow": 50, "lookback": 20, "stop": 1.5, "rr": 2.0, "hold": 24},
            {"fast": 20, "slow": 100, "lookback": 40, "stop": 2.0, "rr": 2.5, "hold": 40},
        ],
        "mean_reversion": [
            {"fast": 10, "slow": 40, "z": 1.5, "rsi_low": 35, "rsi_high": 65, "mean_period": 30, "stop": 1.5, "rr": 1.2, "hold": 16},
            {"fast": 10, "slow": 50, "z": 2.0, "rsi_low": 30, "rsi_high": 70, "mean_period": 40, "stop": 1.8, "rr": 1.5, "hold": 24},
        ],
        "momentum": [
            {"fast": 9, "slow": 35, "lookback": 4, "move": 0.003, "stop": 1.5, "rr": 2.0, "hold": 16},
            {"fast": 20, "slow": 50, "lookback": 8, "move": 0.006, "stop": 2.0, "rr": 2.5, "hold": 32},
        ],
        "volatility_breakout": [
            {"fast": 20, "slow": 50, "vol": 1.3, "stop": 1.5, "rr": 2.0, "hold": 16},
            {"fast": 20, "slow": 100, "vol": 1.6, "stop": 2.0, "rr": 2.5, "hold": 24},
        ],
    }
    folds = ((0.50, 0.65), (0.65, 0.80), (0.80, 0.95))
    all_oos = {}
    for family, configs in families.items():
        family_oos = []
        print(f"خانواده: {family}")
        for fold_no, (train_frac, test_frac) in enumerate(folds, 1):
            train_end = int(len(candles) * train_frac)
            test_end = int(len(candles) * test_frac)
            train = candles[:train_end]
            # 250-bar warmup is included, but only trades entered after split count.
            test = candles[max(0, train_end - 250):test_end]
            candidates = []
            eligible = []
            for config_no, params in enumerate(configs, 1):
                trades = simulate_strategy_family(train, family, params)
                stats = _trade_metrics(trades)
                print(
                    f"    config {config_no}: train n={stats['n']} "
                    f"avg={stats['avg']*100:+.3f}% PF={stats['pf']:.2f} "
                    f"win={stats['win']*100:.1f}%"
                )
                if stats["n"] >= 25:
                    candidates.append((stats["avg"], params, stats))
                if stats["n"] >= 25 and stats["avg"] > 0 and stats["pf"] >= 1.10:
                    eligible.append((stats["avg"], params, stats))
            # For diagnosis, test the best training-only configuration even
            # when it is losing. This does NOT relax the acceptance criteria.
            if not candidates:
                print(f"  fold {fold_no}: همه پیکربندی‌ها کمتر از ۲۵ معامله داشتند؛ OOS غیرقابل ارزیابی.")
                continue
            if eligible:
                _, selected, train_stats = max(eligible, key=lambda x: x[0])
                selection_status = "قبول اولیه"
            else:
                _, selected, train_stats = max(candidates, key=lambda x: x[0])
                selection_status = "بهترینِ ضعیف؛ رد معیار آموزش"
            print(f"  fold {fold_no}: انتخاب تشخیصی={selection_status}")
            out = simulate_strategy_family(test, family, selected)
            split_time = candles[train_end]["time"]
            out = [t for t in out if t["entry_time"] >= split_time]
            stats = _trade_metrics(out)
            family_oos.extend(out)
            print(
                f"  fold {fold_no}: train n={train_stats['n']} avg={train_stats['avg']*100:+.3f}% PF={train_stats['pf']:.2f} | "
                f"OOS n={stats['n']} avg={stats['avg']*100:+.3f}% compound={stats['compound']*100:+.2f}% "
                f"DD={stats['dd']*100:.2f}% PF={stats['pf']:.2f}"
            )
        all_oos[family] = family_oos
        m = _trade_metrics(family_oos)
        print(
            f"  جمع خارج‌نمونه {family}: n={m['n']} win={m['win']*100:.1f}% "
            f"net_avg={m['avg']*100:+.3f}% gross_after_slip_avg="
            f"{(sum(t.get('gross_after_slippage', 0.0) for t in family_oos) / len(family_oos) * 100) if family_oos else 0.0:+.3f}% "
            f"avg_fee={(sum(t.get('fee_paid', 0.0) for t in family_oos) / len(family_oos) * 100) if family_oos else 0.0:.3f}% "
            f"compound={m['compound']*100:+.2f}% DD={m['dd']*100:.2f}% "
            f"PF={m['pf']:.2f} max_loss_streak={m['max_loss_streak']}"
        )
    ranked = sorted(
        (( _trade_metrics(v)["avg"], k, _trade_metrics(v)) for k, v in all_oos.items()),
        reverse=True,
    )
    print("--- رتبه‌بندی نهایی صرفاً بر اساس معاملات خارج از نمونه ---")
    for _, name, m in ranked:
        print(f"{name}: n={m['n']} avg={m['avg']*100:+.3f}% PF={m['pf']:.2f} compound={m['compound']*100:+.2f}%")
    if not ranked or ranked[0][2]["n"] < 60 or ranked[0][2]["avg"] <= 0 or ranked[0][2]["pf"] < 1.10:
        print("حکم آزمایشگاه: فعلاً هیچ خانواده‌ای شایسته سیگنال زنده نیست؛ قفل حفظ شود.")
    else:
        best_name, best = ranked[0][1], ranked[0][2]
        ci = _bootstrap_mean_ci([t["net"] for t in all_oos[best_name]])
        if ci and ci[0] > 0:
            print(f"حکم آزمایشگاه: {best_name} فقط نامزد paper trading است؛ bootstrap CI پایین مثبت. معامله زنده همچنان نیازمند آزمون forward است.")
        else:
            print(f"حکم آزمایشگاه: {best_name} برنده نسبی است اما برتری آماری اثبات نشد؛ فقط پژوهشی.")



def main():
    validate_accounting()
    validate_intrabar_pressure()
    validate_multitimeframe_trend()
    validate_donchian_engine()
    validate_trend_pullback_engine()
    print("آزمون فرمول سود و زیان لانگ/شرت: موفق")
    print(f"BTC TRAP DETECTOR | بک‌تست تشخیصی | {DAYS} روز | کندل ۱۵ دقیقه")
    candles = fetch_history()
    if len(candles) < 500:
        raise RuntimeError(f"کندل بسته‌شده کافی نیست: {len(candles)}")
    print(f"تعداد کندل: {len(candles)}")
    print(f"از: {datetime.fromtimestamp(candles[0]['time']/1000, timezone.utc)}")
    print(f"تا: {datetime.fromtimestamp(candles[-1]['time']/1000, timezone.utc)}")
    print(
        f"کارمزد هر سمت={FEE_PER_SIDE*100:.3f}% | "
        f"لغزش فرضی هر سمت={SLIPPAGE_PER_SIDE*100:.3f}%"
    )
    print("ورود: بازشدن کندل بعد از سیگنال | یک معامله هم‌زمان | خروج: پایان افق ثابت")
    print("--- کل بازه (صرفاً توصیفی) ---")
    for horizon in HORIZONS:
        report(candles, horizon, "کل")
    # Chronological holdout: final 30% is reported separately.
    split = int(len(candles) * 0.70)
    train = candles[:split]
    test = candles[split - 60:]  # keep 60 warm-up candles before holdout
    print("--- بخش ابتدایی ۷۰٪ ---")
    for horizon in HORIZONS:
        report(train, horizon, "۷۰٪ اول")
    print("--- بخش پایانی ۳۰٪ (خارج از نمونه زمانی) ---")
    for horizon in HORIZONS:
        report(test, horizon, "۳۰٪ آخر")

    print("--- آزمون جداگانه لانگ و شرت؛ انتخاب سمت فقط با ۷۰٪ اول ---")
    side_candidates = []
    for side in ("LONG", "SHORT"):
        trades, _, _ = simulate(train, 4, allowed_side=side)
        avg_net = sum(t["net"] for t in trades) / len(trades) if trades else -1.0
        side_candidates.append((avg_net, side, len(trades)))
        print(f"آموزش {side}: تعداد={len(trades)}، میانگین خالص={avg_net*100:+.3f}%")
    best_side = max(side_candidates, key=lambda x: x[0])
    print(f"سمت منتخب فقط بر اساس آموزش: {best_side[1]}؛ اکنون ارزیابی جداگانه روی ۳۰٪ پایانی")
    for horizon in HORIZONS:
        report(test, horizon, f"آزمون فقط {best_side[1]}", allowed_side=best_side[1])
    print("--- آزمون فیلتر تأیید ادامه حرکت؛ فقط پژوهشی، بدون تغییر سیگنال زنده ---")
    print("قانون: پس از نامزد خرید/فروش، کندل ۱۵ دقیقه بعد باید در همان جهت بسته شود؛ ورود در بازشدن کندل بعدی.")
    for horizon in HORIZONS:
        report(train, horizon, "آموزش با تأیید ادامه", follow_through=True)
    print("--- نتیجه فیلتر تأیید ادامه روی ۳۰٪ خارج از نمونه ---")
    for horizon in HORIZONS:
        report(test, horizon, "آزمون با تأیید ادامه", follow_through=True)
    print("--- انتخاب آستانه فقط با ۷۰٪ اول؛ آزمون روی ۳۰٪ پایانی ---")
    threshold_grid = ((3, 2), (4, 2), (4, 3), (5, 2), (5, 3), (6, 3))
    candidates = []
    for min_score, min_gap in threshold_grid:
        trades, _, _ = simulate(train, 1, min_score=min_score, min_gap=min_gap)
        if len(trades) < 30:
            print(f"آستانه امتیاز={min_score} فاصله={min_gap}: نمونه ناکافی ({len(trades)} معامله)")
            continue
        avg_net = sum(t["net"] for t in trades) / len(trades)
        win_rate = sum(t["net"] > 0 for t in trades) / len(trades)
        candidates.append((avg_net, min_score, min_gap, len(trades), win_rate))
        print(
            f"آستانه امتیاز={min_score} فاصله={min_gap} | "
            f"معامله={len(trades)} | برد={win_rate*100:.1f}% | "
            f"میانگین خالص={avg_net*100:+.3f}%"
        )
    if candidates:
        best = max(candidates, key=lambda item: item[0])
        _, best_score, best_gap, best_count, best_win = best
        print(
            f"تنظیم منتخب صرفاً بر اساس ۷۰٪ اول: امتیاز={best_score}، "
            f"فاصله={best_gap}؛ تعداد آموزش={best_count}، برد آموزش={best_win*100:.1f}%"
        )
        if best[0] <= 0:
            print("هشدار: حتی بهترین تنظیم در داده آموزشی امید ریاضی خالص مثبت ندارد؛ تنظیم منتخب، سیگنال قابل معامله محسوب نمی‌شود.")
        for horizon in HORIZONS:
            report(
                test, horizon, f"۳۰٪ آزمون با آستانه {best_score}/{best_gap}",
                min_score=best_score, min_gap=best_gap
            )
    else:
        print("هیچ تنظیمی با حداقل ۳۰ معامله در داده آموزشی پیدا نشد؛ نتیجه قابل ارزیابی نیست.")
    research_donchian(candles)
    research_trend_pullback(candles)
    research_robustness(candles)
    research_strategy_zoo(candles)
    print("--- محدودیت‌ها ---")
    print("بخش ۳۰٪ پایانی جداگانه گزارش می‌شود؛ این holdout ساده است، نه تضمین تعمیم‌پذیری.")
    print("این آزمایش فقط کندل‌های اسپات Binance را دارد؛ دفتر سفارش، معاملات لحظه‌ای و لیکوییدیشن تاریخی وارد بک‌تست نشده‌اند.")
    print("کارمزد و لغزش فرضی‌اند؛ قبل از تصمیم واقعی باید با هزینه واقعی حساب KCEX جایگزین شوند.")
    print("عملکرد لانگ و شرت جداگانه گزارش می‌شود؛ نتایج هر سمت برای تشخیص ضعف است، نه انتخاب دلخواه سمت سودده.")
    print("آستانه‌ها فقط با ۷۰٪ ابتدایی انتخاب می‌شوند؛ ۳۰٪ پایانی برای ارزیابی جدا نگه داشته می‌شود.")
    print("این بک‌تست سود آینده را تضمین نمی‌کند و آزمون تاریخی جایگزین اجرای آزمایشی زنده نیست.")


if __name__ == "__main__":
    main()
