import os
import json
import time
import base64
import math
import requests
from datetime import datetime, timezone

# BTC TRAP DETECTOR V7.5
# One timeframe only: CLOSED 15-minute Binance candles.
# Detects liquidity sweeps, failed breakouts, rejection/absorption-like candles,
# and confirms direction without instant LONG <-> SHORT flips.

BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "").strip()
GITHUB_TOKEN = os.getenv("GITHUB_TOKEN", "").strip()
GITHUB_REPOSITORY = os.getenv("GITHUB_REPOSITORY", "").strip()
GITHUB_REF_NAME = os.getenv("GITHUB_REF_NAME", "main").strip()
COINGECKO_DEMO_API_KEY = os.getenv("COINGECKO_DEMO_API_KEY", "").strip()

SYMBOL = "BTCUSDT"
BINANCE_BASE = "https://data-api.binance.vision"
STATE_PATH = "signal_state.json"
REPORT_INTERVAL_SECONDS = 900
TIMEOUT = 15
LOG_CONFIRMATION = True
# User explicitly requested live directional signals for manual testing.
# This enables BUY/SELL output only; it does not place or close exchange orders.
LIVE_SIGNALS_ENABLED = True

SESSION = requests.Session()
SESSION.headers.update({"User-Agent": "BTC-Trap-Detector-V7.4/1.0", "Accept": "application/json"})


def log(message):
    print(str(message), flush=True)


def safe_float(value, default=None):
    try:
        number = float(value)
        return number if math.isfinite(number) else default
    except (TypeError, ValueError):
        return default


def get_json(url, params=None):
    response = SESSION.get(url, params=params, timeout=TIMEOUT)
    response.raise_for_status()
    return response.json()


def ema(values, period):
    if len(values) < period:
        return None
    alpha = 2.0 / (period + 1.0)
    value = sum(values[:period]) / period
    for item in values[period:]:
        value = alpha * item + (1.0 - alpha) * value
    return value


def optional_json(url, params=None):
    try:
        return get_json(url, params)
    except (requests.RequestException, ValueError, TypeError) as exc:
        log(f"داده تکمیلی در دسترس نیست: {url} | {exc}")
        return None


def get_coingecko_btc_price():
    """Fetch an independent BTC/USD spot reference; never use it to create a trade signal."""
    if not COINGECKO_DEMO_API_KEY:
        log("CoinGecko reference unavailable: demo API key is not configured.")
        return None
    try:
        response = SESSION.get(
            "https://api.coingecko.com/api/v3/simple/price",
            params={"ids": "bitcoin", "vs_currencies": "usd"},
            headers={"x-cg-demo-api-key": COINGECKO_DEMO_API_KEY},
            timeout=TIMEOUT,
        )
        response.raise_for_status()
        payload = response.json()
        price = safe_float((payload.get("bitcoin") or {}).get("usd"))
        if price is None or price <= 0:
            raise ValueError("CoinGecko returned an invalid BTC/USD price")
        log(f"CoinGecko reference price: {price:.2f} USD")
        return price
    except (requests.RequestException, ValueError, TypeError, AttributeError) as exc:
        log(f"CoinGecko reference unavailable: {exc}")
        return None


def calculate_book_imbalance(book, price):
    """Return imbalance only when both sides cover the full +/-0.5% band."""
    price = safe_float(price)
    if price is None or price <= 0 or not isinstance(book, dict):
        return None
    bids, asks = book.get("bids"), book.get("asks")
    if not isinstance(bids, list) or not isinstance(asks, list) or not bids or not asks:
        return None
    try:
        bid_levels = [(float(p), float(q)) for p, q in bids]
        ask_levels = [(float(p), float(q)) for p, q in asks]
    except (TypeError, ValueError):
        return None
    if any(not math.isfinite(p) or not math.isfinite(q) or p <= 0 or q < 0
           for p, q in bid_levels + ask_levels):
        return None
    lower, upper = price * 0.995, price * 1.005
    # Binance returns each side sorted from best to worst. If the final
    # returned level does not reach the band edge, depth is incomplete.
    if min(p for p, _ in bid_levels) > lower or max(p for p, _ in ask_levels) < upper:
        return None
    bid_notional = sum(p * q for p, q in bid_levels if p >= lower)
    ask_notional = sum(p * q for p, q in ask_levels if p <= upper)
    total = bid_notional + ask_notional
    return (bid_notional - ask_notional) / total if total > 0 else None


def get_microstructure(price, closed_candle_start_ms):
    """Live order book plus trade flow aligned to the latest CLOSED 15m candle."""
    context = {
        "book_imbalance": None, "trade_delta": None,
        "open_interest": None, "funding": None,
        "open_interest_source": None, "funding_source": None,
        "buy_quote": None, "sell_quote": None, "trade_window_complete": False,
    }

    # 100 levels often fail to span the full +/-0.5% price band; request
    # 1000 levels so the imbalance is calculated only from sufficiently broad depth.
    book = optional_json(f"{BINANCE_BASE}/api/v3/depth",
                         {"symbol": SYMBOL, "limit": 1000})
    context["book_imbalance"] = calculate_book_imbalance(book, price)
    if isinstance(book, dict):
        bids, asks = book.get("bids") or [], book.get("asks") or []
        bid_edge = safe_float(bids[-1][0]) if bids else None
        ask_edge = safe_float(asks[-1][0]) if asks else None
        lower, upper = price * 0.995, price * 1.005
        log(
            "Order book diagnostic: "
            f"bids={len(bids)}, asks={len(asks)}, "
            f"bid_edge={bid_edge}, ask_edge={ask_edge}, "
            f"required_band=[{lower:.2f}, {upper:.2f}], "
            f"imbalance={context['book_imbalance']}"
        )
    else:
        log("Order book diagnostic: API response unavailable or invalid.")

    # Fetch the complete 15-minute aggregate-trade window. A single
    # 500-trade response can cover only a fraction of an active market.
    candle_start_ms = int(closed_candle_start_ms)
    candle_end_ms = candle_start_ms + 15 * 60 * 1000
    trades = []
    next_params = {
        "symbol": SYMBOL,
        "startTime": candle_start_ms,
        "endTime": candle_end_ms - 1,
        "limit": 1000,
    }
    trade_window_complete = False
    for page in range(100):
        batch = optional_json(f"{BINANCE_BASE}/api/v3/aggTrades", next_params)
        if not isinstance(batch, list) or not batch:
            trade_window_complete = bool(trades)
            break
        trades.extend(batch)
        # Reaching the present edge of the requested window completes the
        # pagination even when the final page contains exactly 1000 records.
        if int(batch[-1].get("T", 0)) >= candle_end_ms - 90_000:
            trade_window_complete = True
            break
        if len(batch) < 1000:
            trade_window_complete = True
            break
        # aggTrade IDs are sequential; fromId avoids skipping trades sharing
        # the same millisecond timestamp.
        next_params = {"symbol": SYMBOL, "fromId": int(batch[-1]["a"]) + 1, "limit": 1000}
    if trades:
        buy_quote = 0.0
        sell_quote = 0.0
        recent_trades = [
            trade for trade in trades
            if candle_start_ms <= int(trade.get("T", 0)) < candle_end_ms
        ]
        oldest_ms = min(int(t["T"]) for t in recent_trades) if recent_trades else 0
        newest_ms = max(int(t["T"]) for t in recent_trades) if recent_trades else 0
        trade_window_complete = (
            trade_window_complete
            and oldest_ms <= candle_start_ms + 30_000
            and newest_ms >= candle_end_ms - 90_000
        )
        context["trade_window_complete"] = trade_window_complete
        if trade_window_complete:
            for trade in recent_trades:
                quote = float(trade["p"]) * float(trade["q"])
                if trade.get("m") is False:
                    buy_quote += quote
                else:
                    sell_quote += quote
            total = buy_quote + sell_quote
            if total > 0:
                context["trade_delta"] = (buy_quote - sell_quote) / total
                context["buy_quote"] = buy_quote
                context["sell_quote"] = sell_quote
        else:
            log("دلتا معاملات غیرفعال شد: پوشش کامل کندل بسته‌شده ۱۵ دقیقه تأیید نشد")

    futures_base = "https://fapi.binance.com"
    oi = optional_json(f"{futures_base}/fapi/v1/openInterest",
                       {"symbol": SYMBOL})
    if isinstance(oi, dict):
        context["open_interest"] = safe_float(oi.get("openInterest"))

    premium = optional_json(f"{futures_base}/fapi/v1/premiumIndex",
                            {"symbol": SYMBOL})
    if isinstance(premium, dict):
        context["funding"] = safe_float(premium.get("lastFundingRate"))
        context["funding_source"] = "Binance"

    if context["open_interest"] is not None:
        context["open_interest_source"] = "Binance"

    # Do not silently substitute another exchange's derivatives metrics.
    # Binance Futures may be blocked with HTTP 451 on hosted runners; unavailable
    # OI/funding remain explicitly missing rather than mixing venue-specific data.

    return context


def ichimoku_midpoint(highs, lows, period):
    if len(highs) < period or len(lows) < period:
        return None
    return (max(highs[-period:]) + min(lows[-period:])) / 2.0


def fetch_ichimoku_timeframe(interval, label):
    """Ichimoku from native Binance candles; use closed bars only."""
    raw = get_json(f"{BINANCE_BASE}/api/v3/klines", {
        "symbol": SYMBOL, "interval": interval, "limit": 140
    })
    if not isinstance(raw, list) or len(raw) < 80:
        raise RuntimeError(f"کندل کافی برای ایچیموکو {label} نیست")
    rows = raw[:-1]  # discard the still-forming candle
    highs = [safe_float(row[2]) for row in rows]
    lows = [safe_float(row[3]) for row in rows]
    closes = [safe_float(row[4]) for row in rows]
    if any(v is None for v in highs + lows + closes):
        raise RuntimeError(f"داده نامعتبر ایچیموکو {label}")
    tenkan = ichimoku_midpoint(highs, lows, 9)
    kijun = ichimoku_midpoint(highs, lows, 26)
    span_b_projected = ichimoku_midpoint(highs, lows, 52)
    span_a_projected = (tenkan + kijun) / 2.0 if tenkan is not None and kijun is not None else None

    # Cloud visible at the current candle is based on values calculated 26 bars earlier.
    idx = len(rows) - 1 - 26
    if idx < 51:
        raise RuntimeError(f"تاریخچه هم‌تراز ابر ایچیموکو {label} کافی نیست")
    past_tenkan = ichimoku_midpoint(highs[:idx + 1], lows[:idx + 1], 9)
    past_kijun = ichimoku_midpoint(highs[:idx + 1], lows[:idx + 1], 26)
    cloud_a = (past_tenkan + past_kijun) / 2.0 if past_tenkan is not None and past_kijun is not None else None
    cloud_b = ichimoku_midpoint(highs[:idx + 1], lows[:idx + 1], 52)
    price = closes[-1]
    cloud_top = max(cloud_a, cloud_b)
    cloud_bottom = min(cloud_a, cloud_b)
    if price > cloud_top and tenkan > kijun:
        status = "صعودی"
        setup = "نامزد خرید"
    elif price < cloud_bottom and tenkan < kijun:
        status = "نزولی"
        setup = "نامزد فروش"
    else:
        status = "خنثی"
        setup = "صبر"
    return {
        "timeframe": label, "status": status, "setup": setup,
        "price": price, "tenkan": tenkan, "kijun": kijun,
        "cloud_top": cloud_top, "cloud_bottom": cloud_bottom,
        "future_a": span_a_projected, "future_b": span_b_projected,
        "candle_time": int(rows[-1][0]),
    }


def get_ichimoku_multi():
    results = {}
    for interval, label in (("5m", "۵ دقیقه"), ("15m", "۱۵ دقیقه"),
                            ("1h", "۱ ساعت"), ("4h", "۴ ساعت")):
        try:
            results[label] = fetch_ichimoku_timeframe(interval, label)
        except (requests.RequestException, RuntimeError, ValueError, TypeError) as exc:
            log(f"ایچیموکو {label} در دسترس نیست: {exc}")
            results[label] = {"timeframe": label, "status": "ناموجود",
                              "setup": "داده کافی/در دسترس نیست"}
    return results


def get_market():
    raw = get_json(f"{BINANCE_BASE}/api/v3/klines", {
        "symbol": SYMBOL, "interval": "15m", "limit": 400
    })
    if not isinstance(raw, list) or len(raw) < 70:
        raise RuntimeError("داده کندل ۱۵ دقیقه کافی نیست")

    # The last Binance kline is still forming; never use it for a signal.
    rows = raw[:-1]
    now_ms = int(time.time() * 1000)
    latest_closed_time = int(rows[-1][0]) + 15 * 60 * 1000
    if now_ms - latest_closed_time > 30 * 60 * 1000:
        raise RuntimeError("آخرین کندل بسته‌شده ۱۵ دقیقه بیش از حد قدیمی است؛ سیگنال صادر نشد")
    for previous_row, current_row in zip(rows, rows[1:]):
        if int(current_row[0]) - int(previous_row[0]) != 15 * 60 * 1000:
            raise RuntimeError("بین کندل‌های ۱۵ دقیقه‌ای شکاف داده وجود دارد؛ تحلیل متوقف شد")
    candles = []
    for row in rows:
        candles.append({
            "time": int(row[0]),
            "open": safe_float(row[1]),
            "high": safe_float(row[2]),
            "low": safe_float(row[3]),
            "close": safe_float(row[4]),
            "volume": safe_float(row[5], 0.0),
            "taker_buy": safe_float(row[9], 0.0),
        })

    ticker = get_json(f"{BINANCE_BASE}/api/v3/ticker/price", {"symbol": SYMBOL})
    price = safe_float(ticker.get("price"))
    if price is None:
        raise RuntimeError("قیمت لحظه‌ای بیت‌کوین دریافت نشد")
    context = get_microstructure(price, candles[-1]["time"])
    context["coingecko_price_usd"] = get_coingecko_btc_price()
    if context["coingecko_price_usd"] is not None:
        # Binance is quoted in USDT while CoinGecko is quoted in USD; this is
        # a rough independent reference, not a basis-sensitive trading input.
        context["coingecko_vs_binance_pct"] = (
            context["coingecko_price_usd"] / price - 1.0
        ) * 100.0
    else:
        context["coingecko_vs_binance_pct"] = None
    return candles, price, context


def aggregate_closed_candles(candles, group_size):
    """Aggregate only complete, time-aligned groups of closed 15m candles."""
    bucket_ms = group_size * 15 * 60 * 1000
    groups = {}
    for candle in candles:
        bucket = (int(candle["time"]) // bucket_ms) * bucket_ms
        groups.setdefault(bucket, []).append(candle)
    aggregated = []
    step = 15 * 60 * 1000
    for start in sorted(groups):
        group = sorted(groups[start], key=lambda item: item["time"])
        if len(group) != group_size:
            continue
        if any(int(item["time"]) != start + index * step
               for index, item in enumerate(group)):
            continue
        aggregated.append({
            "time": start,
            "open": group[0]["open"],
            "high": max(item["high"] for item in group),
            "low": min(item["low"] for item in group),
            "close": group[-1]["close"],
            "volume": sum(item["volume"] for item in group),
            "taker_buy": sum(item["taker_buy"] for item in group),
        })
    return aggregated


def get_higher_timeframe_trend(candles):
    """Use only fully closed 1h and 4h bars derived from closed 15m data."""
    hourly = aggregate_closed_candles(candles, 4)
    four_hour = aggregate_closed_candles(candles, 16)
    if len(hourly) < 55 or len(four_hour) < 21:
        return {"direction": "MIXED", "hourly": len(hourly), "four_hour": len(four_hour)}
    h1_closes = [item["close"] for item in hourly]
    h4_closes = [item["close"] for item in four_hour]
    h1_fast = ema(h1_closes, 20)
    h1_slow = ema(h1_closes, 50)
    h4_ema = ema(h4_closes, 20)
    if h1_fast is None or h1_slow is None or h4_ema is None:
        direction = "MIXED"
    elif h1_fast > h1_slow and h4_closes[-1] > h4_ema:
        direction = "UP"
    elif h1_fast < h1_slow and h4_closes[-1] < h4_ema:
        direction = "DOWN"
    else:
        direction = "MIXED"
    return {"direction": direction, "hourly": len(hourly), "four_hour": len(four_hour)}


def analyze_traps(candles, context=None, min_score=3, min_gap=2):
    if len(candles) < 60:
        raise RuntimeError("برای تحلیل تله‌ها کندل کافی وجود ندارد")

    last = candles[-1]
    previous = candles[-2]
    prior = candles[-21:-1]
    closes = [c["close"] for c in candles]
    highs = [c["high"] for c in candles]
    lows = [c["low"] for c in candles]
    volumes = [c["volume"] for c in candles]

    fast = ema(closes[-80:], 9)
    slow = ema(closes[-100:], 21)
    fast_prev = ema(closes[-81:-1], 9)
    slow_prev = ema(closes[-101:-1], 21)

    tr_values = []
    for i in range(-14, 0):
        c = candles[i]
        pclose = candles[i - 1]["close"]
        tr_values.append(max(c["high"] - c["low"],
                             abs(c["high"] - pclose),
                             abs(c["low"] - pclose)))
    atr = sum(tr_values) / len(tr_values)
    if atr <= 0:
        raise RuntimeError("محاسبه دامنه نوسان نامعتبر است")

    avg_volume = sum(c["volume"] for c in candles[-21:-1]) / 20.0
    volume_ratio = last["volume"] / avg_volume if avg_volume > 0 else 0.0

    candle_range = max(last["high"] - last["low"], 1e-12)
    body = abs(last["close"] - last["open"])
    upper_wick = last["high"] - max(last["open"], last["close"])
    lower_wick = min(last["open"], last["close"]) - last["low"]
    close_location = (last["close"] - last["low"]) / candle_range

    # Levels are calculated only from candles BEFORE the latest closed candle.
    prior_high = max(c["high"] for c in prior)
    prior_low = min(c["low"] for c in prior)

    # A sweep pierces a prior liquidity level but closes back inside it.
    sweep_high = (
        last["high"] > prior_high + 0.05 * atr
        and last["close"] < prior_high
        and upper_wick / candle_range >= 0.30
    )
    sweep_low = (
        last["low"] < prior_low - 0.05 * atr
        and last["close"] > prior_low
        and lower_wick / candle_range >= 0.30
    )

    # A breakout is considered stronger only when the candle closes beyond
    # the level with meaningful body and volume. A wick alone is not enough.
    real_break_up = (
        last["close"] > prior_high + 0.03 * atr
        and close_location >= 0.72
        and body / candle_range >= 0.50
        and volume_ratio >= 1.25
    )
    real_break_down = (
        last["close"] < prior_low - 0.03 * atr
        and close_location <= 0.28
        and body / candle_range >= 0.50
        and volume_ratio >= 1.25
    )

    # High-volume candle with little progress and a rejection wick can be
    # an absorption/rejection clue, not proof of hidden institutional orders.
    absorption_buy = (
        volume_ratio >= 1.60
        and body / candle_range <= 0.35
        and lower_wick / candle_range >= 0.40
        and close_location >= 0.55
    )
    absorption_sell = (
        volume_ratio >= 1.60
        and body / candle_range <= 0.35
        and upper_wick / candle_range >= 0.40
        and close_location <= 0.45
    )

    up_trend = fast is not None and slow is not None and fast > slow and last["close"] > fast
    down_trend = fast is not None and slow is not None and fast < slow and last["close"] < fast
    fast_rising = fast is not None and fast_prev is not None and fast > fast_prev
    fast_falling = fast is not None and fast_prev is not None and fast < fast_prev

    # Binance kline taker-buy base volume covers this exact CLOSED 15m candle.
    # Core signal therefore does not depend on a truncated aggTrades sample.
    taker_buy_share = last["taker_buy"] / last["volume"] if last["volume"] > 0 else 0.5

    long_score = 0
    short_score = 0
    long_reasons = []
    short_reasons = []
    trap_text = "تله مشخصی دیده نشد"

    if sweep_low:
        long_score += 3
        long_reasons.append("جمع‌کردن نقدینگی زیر کف و برگشت قیمت")
        trap_text = "احتمال تله فروشندگان"
    if sweep_high:
        short_score += 3
        short_reasons.append("جمع‌کردن نقدینگی بالای سقف و برگشت قیمت")
        trap_text = "احتمال تله خریداران"

    if real_break_up:
        long_score += 2
        long_reasons.append("شکست سقف با بسته‌شدن قوی و حجم بالاتر")
    if real_break_down:
        short_score += 2
        short_reasons.append("شکست کف با بسته‌شدن قوی و حجم بالاتر")

    if absorption_buy:
        long_score += 2
        long_reasons.append("حجم بالا با پس‌زدن قیمت از کف؛ نشانه جذب فروش")
    if absorption_sell:
        short_score += 2
        short_reasons.append("حجم بالا با پس‌زدن قیمت از سقف؛ نشانه جذب خرید")

    if up_trend:
        long_score += 1
        long_reasons.append("جهت حرکت کوتاه‌مدت رو به بالا")
    if down_trend:
        short_score += 1
        short_reasons.append("جهت حرکت کوتاه‌مدت رو به پایین")

    if fast_rising and last["close"] > previous["close"]:
        long_score += 1
    if fast_falling and last["close"] < previous["close"]:
        short_score += 1

    if taker_buy_share >= 0.58:
        long_score += 1
        long_reasons.append("برتری خریداران در معاملات اخیر")
    elif taker_buy_share <= 0.42:
        short_score += 1
        short_reasons.append("برتری فروشندگان در معاملات اخیر")

    # Independent live microstructure evidence. Missing feeds never create a signal.
    context = context or {}
    trade_delta = context.get("trade_delta")
    book_imbalance = context.get("book_imbalance")
    if trade_delta is not None:
        if trade_delta >= 0.15:
            long_score += 1
            long_reasons.append("جریان معاملات اجراشده به نفع خریداران است")
        elif trade_delta <= -0.15:
            short_score += 1
            short_reasons.append("جریان معاملات اجراشده به نفع فروشندگان است")

    if book_imbalance is not None:
        if book_imbalance >= 0.18:
            long_score += 1
            long_reasons.append("عمق سفارش‌های خرید در محدوده نزدیک بیشتر است")
        elif book_imbalance <= -0.18:
            short_score += 1
            short_reasons.append("عمق سفارش‌های فروش در محدوده نزدیک بیشتر است")

    funding = context.get("funding")
    # Funding contributes to the score only when it comes from Binance.
    # A Bybit fallback is shown for context but is not mixed into KCEX-oriented signals.
    if funding is not None and context.get("funding_source") == "Binance":
        if funding >= 0.0005:
            short_score += 1
            short_reasons.append("فاندینگ مثبت Binance و ازدحام احتمالی سمت لانگ")
        elif funding <= -0.0005:
            long_score += 1
            long_reasons.append("فاندینگ منفی Binance و ازدحام احتمالی سمت شرت")

    # A fresh sweep against a breakout warns against chasing the breakout.
    if sweep_high:
        long_score = min(long_score, 1)
    if sweep_low:
        short_score = min(short_score, 1)

    # Do not issue an entry when executed trade flow and visible book pressure
    # strongly disagree. A single book snapshot can be spoofed, so conflict means WAIT.
    flow_conflict = (
        trade_delta is not None and book_imbalance is not None
        and ((trade_delta >= 0.15 and book_imbalance <= -0.18)
             or (trade_delta <= -0.15 and book_imbalance >= 0.18))
    )

    if flow_conflict:
        candidate = "WAIT"
        reasons = ["جریان معاملات و دفتر سفارش خلاف هم هستند؛ احتمال تله یا جذب سفارش، ورود ممنوع"]
    elif long_score >= min_score and long_score - short_score >= min_gap:
        candidate = "LONG"
        reasons = long_reasons[:3]
    elif short_score >= min_score and short_score - long_score >= min_gap:
        candidate = "SHORT"
        reasons = short_reasons[:3]
    else:
        candidate = "WAIT"
        reasons = []
        if sweep_high or sweep_low:
            reasons.append("حرکت مشکوک به شکار حدضرر است؛ ورود عجولانه خطرناک است")
        elif real_break_up or real_break_down:
            reasons.append("شکست هنوز برتری قاطع برای ورود نداده است")
        elif long_score == short_score:
            reasons.append("قدرت خریدار و فروشنده نزدیک به هم است")
        else:
            reasons.append("نشانه‌های ورود هنوز هم‌جهت و کافی نیستند")

    if sweep_high and sweep_low:
        trap_text = "نوسان دوطرفه؛ احتمال شکار حدضرر در هر دو سمت"
        candidate = "WAIT"
        reasons = ["هر دو سمت نقدینگی زده شده؛ تا روشن‌شدن جهت صبر کن"]

    # Do not take a 15m setup against the aligned 1h + 4h market regime.
    higher_trend = get_higher_timeframe_trend(candles)
    if candidate == "LONG" and higher_trend["direction"] != "UP":
        candidate = "WAIT"
        reasons = ["جهت ۱ساعته و ۴ساعته خرید را تأیید نمی‌کند؛ ورود متوقف شد"]
    elif candidate == "SHORT" and higher_trend["direction"] != "DOWN":
        candidate = "WAIT"
        reasons = ["جهت ۱ساعته و ۴ساعته فروش را تأیید نمی‌کند؛ ورود متوقف شد"]

    return {
        "candidate": candidate,
        "higher_timeframe_trend": higher_trend["direction"],
        "reasons": reasons,
        "trap": trap_text,
        "long_score": long_score,
        "short_score": short_score,
        "volume_ratio": volume_ratio,
        "taker_buy_share": taker_buy_share,
        "prior_high": prior_high,
        "prior_low": prior_low,
        "candle_time": last["time"],
        "book_imbalance": context.get("book_imbalance"),
        "trade_delta": context.get("trade_delta"),
        "funding": context.get("funding"),
        "funding_source": context.get("funding_source"),
        "open_interest": context.get("open_interest"),
        "open_interest_source": context.get("open_interest_source"),
        "flow_conflict": flow_conflict,
    }


def detect_intrabar_pressure(price, candles, analysis):
    """Detect fast pressure from 1m closes and the latest closed 15m candle.

    This is an early risk warning, never an automatic LONG/SHORT entry.
    The 1m feed is optional: if unavailable, the 15m-based check still runs.
    """
    last_close = candles[-1]["close"]
    if not last_close or last_close <= 0:
        return {"direction": "NONE", "move_pct": 0.0, "level_break": False,
                "severity": "NONE", "fast_5m_pct": None, "fast_15m_pct": None}

    tr_values = []
    for i in range(-14, 0):
        c = candles[i]
        pclose = candles[i - 1]["close"]
        tr_values.append(max(c["high"] - c["low"],
                             abs(c["high"] - pclose),
                             abs(c["low"] - pclose)))
    atr = sum(tr_values) / len(tr_values)
    move = (price - last_close) / last_close
    prior_high = analysis["prior_high"]
    prior_low = analysis["prior_low"]

    fast_5m = None
    fast_15m = None
    try:
        raw_1m = get_json(f"{BINANCE_BASE}/api/v3/klines",
                          {"symbol": SYMBOL, "interval": "1m", "limit": 20})
        closed_1m = raw_1m[:-1] if isinstance(raw_1m, list) and len(raw_1m) >= 17 else []
        if len(closed_1m) >= 16:
            base_5m = safe_float(closed_1m[-6][4])
            base_15m = safe_float(closed_1m[-16][4])
            if base_5m and base_15m and base_5m > 0 and base_15m > 0:
                fast_5m = (price / base_5m - 1.0) * 100.0
                fast_15m = (price / base_15m - 1.0) * 100.0
    except (requests.RequestException, ValueError, TypeError, IndexError) as exc:
        log(f"هشدار: داده یک‌دقیقه‌ای دریافت نشد؛ بررسی ۱۵ دقیقه‌ای ادامه دارد | {exc}")

    down_threshold = max(0.0035, 0.75 * atr / last_close)
    up_threshold = max(0.0035, 0.75 * atr / last_close)
    down_break = price < prior_low - max(0.0015 * prior_low, 0.25 * atr)
    up_break = price > prior_high + max(0.0015 * prior_high, 0.25 * atr)

    # Short-window momentum catches a fast dump/pump even when price is
    # already close to the previous 15m close. These thresholds only alert.
    fast_down = ((fast_5m is not None and fast_5m <= -0.30)
                 or (fast_15m is not None and fast_15m <= -0.55))
    fast_up = ((fast_5m is not None and fast_5m >= 0.30)
               or (fast_15m is not None and fast_15m >= 0.55))
    strong_down = ((fast_5m is not None and fast_5m <= -0.75)
                   or (fast_15m is not None and fast_15m <= -1.20))
    strong_up = ((fast_5m is not None and fast_5m >= 0.75)
                 or (fast_15m is not None and fast_15m >= 1.20))

    if move <= -down_threshold or down_break or fast_down:
        severity = "STRONG" if (move <= -max(0.0075, 1.5 * atr / last_close)
                                 or down_break or strong_down) else "EARLY"
        return {"direction": "DOWN", "move_pct": move * 100.0,
                "level_break": down_break, "severity": severity,
                "fast_5m_pct": fast_5m, "fast_15m_pct": fast_15m}
    if move >= up_threshold or up_break or fast_up:
        severity = "STRONG" if (move >= max(0.0075, 1.5 * atr / last_close)
                                 or up_break or strong_up) else "EARLY"
        return {"direction": "UP", "move_pct": move * 100.0,
                "level_break": up_break, "severity": severity,
                "fast_5m_pct": fast_5m, "fast_15m_pct": fast_15m}
    return {"direction": "NONE", "move_pct": move * 100.0,
            "level_break": False, "severity": "NONE",
            "fast_5m_pct": fast_5m, "fast_15m_pct": fast_15m}


def default_state():
    return {
        "confirmed_signal": "WAIT",
        "previous_direction": "WAIT",
        "pending_signal": "WAIT",
        "pending_count": 0,
        "last_candle": 0,
        "last_sent_signal": "",
        "last_sent_time": 0,
        "telegram_update_offset": 0,
        "strategy_version": "V7_15M",
        "last_intrabar_alert": "NONE",
        "last_prediction_candle": 0,
        "prediction_history": [],
        "paper_position": None,
        "prediction_stats": {
            "buy_sell_evaluated": 0, "correct": 0,
            "incorrect": 0, "wait_evaluated": 0
        },
    }


def update_prediction_tracker(state, candles, analysis):
    """Record each closed 15m call and score its direction against the close 1h later."""
    stats = state.setdefault("prediction_stats", {
        "buy_sell_evaluated": 0, "correct": 0,
        "incorrect": 0, "wait_evaluated": 0
    })
    history = state.setdefault("prediction_history", [])
    closes_by_time = {int(c["time"]): float(c["close"]) for c in candles}

    for item in history:
        if item.get("evaluated"):
            continue
        target_time = int(item.get("target_time", 0))
        if target_time not in closes_by_time:
            continue
        target_price = closes_by_time[target_time]
        entry_price = float(item["entry_price"])
        change_pct = (target_price / entry_price - 1.0) * 100.0
        item["evaluated"] = True
        item["target_price"] = target_price
        item["change_pct"] = round(change_pct, 5)
        if item.get("signal") == "LONG":
            correct = change_pct > 0
        elif item.get("signal") == "SHORT":
            correct = change_pct < 0
        else:
            stats["wait_evaluated"] = int(stats.get("wait_evaluated", 0)) + 1
            item["correct"] = None
            continue
        item["correct"] = bool(correct)
        stats["buy_sell_evaluated"] = int(stats.get("buy_sell_evaluated", 0)) + 1
        key = "correct" if correct else "incorrect"
        stats[key] = int(stats.get(key, 0)) + 1

    latest = candles[-1]
    candle_time = int(latest["time"])
    if candle_time > int(state.get("last_prediction_candle", 0)):
        signal = analysis.get("raw_candidate", analysis.get("candidate", "WAIT"))
        if signal not in ("LONG", "SHORT"):
            signal = "WAIT"
        history.append({
            "candle_time": candle_time,
            "target_time": candle_time + 4 * 15 * 60 * 1000,
            "entry_price": float(latest["close"]),
            "signal": signal,
            "evaluated": False,
        })
        state["last_prediction_candle"] = candle_time

    state["prediction_history"] = history[-2000:]
    scored = int(stats.get("buy_sell_evaluated", 0))
    correct = int(stats.get("correct", 0))
    accuracy = (100.0 * correct / scored) if scored else 0.0
    log(
        "Prediction tracker: "
        f"evaluated={scored}, correct={correct}, "
        f"incorrect={int(stats.get('incorrect', 0))}, "
        f"directional_accuracy={accuracy:.2f}%, "
        f"waits={int(stats.get('wait_evaluated', 0))}"
    )


def github_headers():
    if not GITHUB_TOKEN or not GITHUB_REPOSITORY:
        raise RuntimeError("دسترسی ذخیره وضعیت گیت‌هاب تنظیم نشده است")
    return {
        "Authorization": f"Bearer {GITHUB_TOKEN}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }


def state_url():
    return f"https://api.github.com/repos/{GITHUB_REPOSITORY}/contents/{STATE_PATH}"


def load_state():
    response = SESSION.get(state_url(), headers=github_headers(),
                           params={"ref": GITHUB_REF_NAME}, timeout=TIMEOUT)
    if response.status_code == 404:
        return default_state()
    response.raise_for_status()
    payload = response.json()
    decoded = base64.b64decode(payload["content"]).decode("utf-8")
    state = json.loads(decoded)
    if state.get("strategy_version") != "V7_15M":
        log("Resetting old 5m signal state for clean 15m start.")
        fresh = default_state()
        fresh["_sha"] = payload.get("sha")
        return fresh
    for key, value in default_state().items():
        state.setdefault(key, value)
    state["_sha"] = payload.get("sha")
    return state


def save_state(state):
    clean = {k: v for k, v in state.items() if not k.startswith("_")}
    encoded = base64.b64encode(json.dumps(clean, ensure_ascii=False,
                                          indent=2).encode("utf-8")).decode("ascii")
    payload = {
        "message": "Update BTC trap detector state",
        "content": encoded,
        "branch": GITHUB_REF_NAME,
    }
    if state.get("_sha"):
        payload["sha"] = state["_sha"]
    response = SESSION.put(state_url(), headers=github_headers(),
                           json=payload, timeout=TIMEOUT)
    if response.status_code not in (200, 201):
        raise RuntimeError(f"ذخیره وضعیت گیت‌هاب ناموفق بود: {response.status_code} {response.text[:250]}")
    state["_sha"] = response.json()["content"]["sha"]


def telegram_manual_request(state):
    if not BOT_TOKEN or not CHAT_ID:
        return False
    offset = int(state.get("telegram_update_offset", 0))
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/getUpdates"
    try:
        response = SESSION.get(url, params={"offset": offset, "limit": 100, "timeout": 0},
                               timeout=10)
        response.raise_for_status()
        payload = response.json()
        if not payload.get("ok"):
            log("Telegram getUpdates not-ok; scheduled analysis continues.")
            return False
        requested = False
        for update in payload.get("result", []):
            state["telegram_update_offset"] = max(
                int(state.get("telegram_update_offset", 0)),
                int(update.get("update_id", 0)) + 1
            )
            message = update.get("message") or update.get("edited_message") or {}
            chat = message.get("chat") or {}
            txt = (message.get("text") or "").strip()
            command = txt.split()[0].split("@")[0].lower() if txt else ""
            if str(chat.get("id", "")) == str(CHAT_ID) and (
                command in ("/analyze", "/analysis") or txt == "اجرای تحلیل 🚀"
            ):
                requested = True
        return requested
    except requests.RequestException as exc:
        if getattr(exc, "response", None) is not None and exc.response.status_code == 409:
            description = ""
            try:
                description = (exc.response.json() or {}).get("description", "")
            except ValueError:
                pass
            webhook_active = None
            pending = None
            try:
                info = SESSION.get(
                    f"https://api.telegram.org/bot{BOT_TOKEN}/getWebhookInfo",
                    timeout=10,
                ).json()
                if info.get("ok"):
                    result = info.get("result") or {}
                    webhook_active = bool(result.get("url"))
                    pending = result.get("pending_update_count")
            except (requests.RequestException, ValueError):
                pass
            log(
                "Telegram 409 conflict; "
                f"webhook_active={webhook_active}, pending_updates={pending}, "
                f"description={description}. Webhook was not changed."
            )
        else:
            log(f"Telegram command check error: {exc}")
        return False


def confirm_signal(state, candidate, candle_time):
    current = state.get("confirmed_signal", "WAIT")
    previous_direction = state.get("previous_direction", current)

    if candle_time <= int(state.get("last_candle", 0)):
        return current, False

    state["last_candle"] = candle_time

    if candidate == "WAIT":
        state["confirmed_signal"] = "WAIT"
        state["pending_signal"] = "WAIT"
        state["pending_count"] = 0
        return "WAIT", current != "WAIT"

    if candidate == current:
        state["previous_direction"] = candidate
        state["pending_signal"] = "WAIT"
        state["pending_count"] = 0
        return current, False

    if state.get("pending_signal") == candidate:
        state["pending_count"] = int(state.get("pending_count", 0)) + 1
    else:
        state["pending_signal"] = candidate
        state["pending_count"] = 1

    # One closed candle to establish a first direction; two consecutive
    # closed candles are required to reverse an established direction.
    required = 2 if previous_direction in ("LONG", "SHORT") and candidate != previous_direction else 1
    if LOG_CONFIRMATION:
        log(f"Signal confirmation: {candidate} {state['pending_count']}/{required}")

    if state["pending_count"] >= required:
        state["confirmed_signal"] = candidate
        state["previous_direction"] = candidate
        state["pending_signal"] = "WAIT"
        state["pending_count"] = 0
        return candidate, True

    return "WAIT", False


def manage_paper_position(state, candles, analysis, final_signal, changed, enabled=True):
    """Manage a hypothetical position using closed 15m candles only."""
    if not enabled:
        return None
    last = candles[-1]
    candle_time = int(last["time"])
    pos = state.get("paper_position")
    event = None
    if pos and pos.get("status") == "OPEN" and candle_time > int(pos.get("last_checked_candle", pos.get("entry_candle", 0))):
        side = pos.get("side")
        stop, target = float(pos["stop"]), float(pos["target"])
        stop_hit = last["low"] <= stop if side == "LONG" else last["high"] >= stop
        target_hit = last["high"] >= target if side == "LONG" else last["low"] <= target
        exit_reason, exit_price = None, None
        if stop_hit:
            exit_reason, exit_price = "حد ضرر فعال شد", stop
        elif target_hit:
            exit_reason, exit_price = "هدف سود ۲R رسید", target
        elif changed and final_signal in ("LONG", "SHORT") and final_signal != side:
            exit_reason, exit_price = "سیگنال مخالف در کندل بسته‌شده تأیید شد", float(last["close"])
        pos["last_checked_candle"] = candle_time
        if exit_reason:
            pnl_pct = (exit_price / float(pos["entry"]) - 1.0) * 100.0
            if side == "SHORT":
                pnl_pct = -pnl_pct
            pos.update({"status": "CLOSED", "exit": round(exit_price, 2), "exit_candle": candle_time,
                        "exit_reason": exit_reason, "pnl_pct": round(pnl_pct, 3)})
            event = {"kind": "CLOSE", "side": side, "entry": pos["entry"], "exit": round(exit_price, 2),
                     "pnl_pct": round(pnl_pct, 3), "reason": exit_reason}
        else:
            close_price = float(last["close"])
            adverse = (float(pos["entry"]) - close_price) if side == "LONG" else (close_price - float(pos["entry"]))
            risk = abs(float(pos["entry"]) - stop)
            warning = adverse >= 0.65 * risk or (analysis.get("raw_candidate") in ("LONG", "SHORT") and analysis.get("raw_candidate") != side)
            event = {"kind": "WARNING" if warning else "HOLD", "side": side, "entry": pos["entry"],
                     "stop": stop, "target": target}
    if (not pos or pos.get("status") != "OPEN") and (not event or event.get("kind") != "CLOSE") and changed and final_signal in ("LONG", "SHORT"):
        tr = []
        for j in range(-14, 0):
            c, p = candles[j], candles[j - 1]
            tr.append(max(c["high"] - c["low"], abs(c["high"] - p["close"]), abs(c["low"] - p["close"])))
        atr_value = sum(tr) / len(tr)
        entry = float(last["close"])
        risk = max(1.2 * atr_value, entry * 0.001)
        stop = entry - risk if final_signal == "LONG" else entry + risk
        target = entry + 2.0 * risk if final_signal == "LONG" else entry - 2.0 * risk
        pos = {"status": "OPEN", "side": final_signal, "entry": round(entry, 2), "stop": round(stop, 2),
               "target": round(target, 2), "risk": round(risk, 2), "entry_candle": candle_time,
               "last_checked_candle": candle_time}
        state["paper_position"] = pos
        event = {"kind": "OPEN", "side": final_signal, "entry": pos["entry"], "stop": pos["stop"],
                 "target": pos["target"]}
    return event


def position_report_line(event):
    if not event:
        return None
    side_label = "خرید" if event["side"] == "LONG" else "فروش"
    if event["kind"] == "OPEN":
        return f"🟢 معامله فرضی {side_label}: ورود {event['entry']:,.2f} | حدضرر {event['stop']:,.2f} | هدف {event['target']:,.2f}"
    if event["kind"] == "CLOSE":
        result = "سود" if event["pnl_pct"] > 0 else "زیان" if event["pnl_pct"] < 0 else "سر‌به‌سر"
        return f"🔴 سیگنال خروج: معامله {side_label} را ببند | {event['reason']} | نتیجه فرضی {result}: {event['pnl_pct']:+.2f}%"
    if event["kind"] == "WARNING":
        return f"🟡 هشدار معامله {side_label} | ورود {event['entry']:,.2f} | حدضرر {event['stop']:,.2f} | هدف {event['target']:,.2f}"
    return f"🟢 معامله {side_label} را نگه‌دار | ورود {event['entry']:,.2f} | حدضرر {event['stop']:,.2f} | هدف {event['target']:,.2f}"

def signal_label(signal):
    if signal == "LONG":
        return "🟢 بخر"
    if signal == "SHORT":
        return "🔴 بفروش"
    return "⚪ صبر کن"


def make_report(price, analysis, final_signal, changed, intrabar=None, position_event=None):
    """Compact Telegram report: only price, final decision and one useful reason."""
    lines = [
        "🐋 BTC | ۱۵ دقیقه",
        f"💰 قیمت: {price:,.2f} دلار",
        f"🎯 سیگنال نهایی: {signal_label(final_signal)}",
    ]

    reasons = analysis.get("reasons") or analysis.get("raw_reasons") or []
    if not LIVE_SIGNALS_ENABLED:
        reason = "قفل ورود فعال است؛ فقط پایش بازار"
    elif reasons:
        reason = str(reasons[0]).strip()
    elif final_signal == "LONG":
        reason = "شرایط ورود خرید تأیید شده"
    elif final_signal == "SHORT":
        reason = "شرایط ورود فروش تأیید شده"
    else:
        reason = "شرایط ورود کامل نیست"

    if len(reason) > 150:
        reason = reason[:147].rstrip() + "..."
    lines.append(f"📌 دلیل: {reason}")

    trap = analysis.get("trap")
    if trap:
        status = str(trap).strip()
        if len(status) > 90:
            status = status[:87].rstrip() + "..."
        lines.append(f"⚠️ وضعیت: {status}")

    position_line = position_report_line(position_event)
    if position_line:
        lines.append(position_line)

    if intrabar and intrabar.get("direction") in ("UP", "DOWN"):
        direction = "بالا" if intrabar["direction"] == "UP" else "پایین"
        lines.append(
            f"⚡ فشار لحظه‌ای: {direction} "
            f"{intrabar.get('move_pct', 0.0):+.2f}%"
        )

    return "\n".join(lines)

def telegram_send(message):
    if not BOT_TOKEN or not CHAT_ID:
        raise RuntimeError("توکن یا شناسه تلگرام تنظیم نشده است")
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    payload = {
        "chat_id": CHAT_ID,
        "text": message,
        "disable_web_page_preview": True,
        "reply_markup": {
            "keyboard": [[{"text": "اجرای تحلیل 🚀"}]],
            "resize_keyboard": True,
            "is_persistent": True,
            "input_field_placeholder": "برای دریافت تحلیل جدید بزن",
        },
    }
    for attempt in range(1, 4):
        try:
            response = SESSION.post(url, json=payload, timeout=20)
            data = response.json()
            if response.status_code == 200 and data.get("ok") is True:
                result = data.get("result") or {}
                log(
                    "Telegram send success: "
                    f"chat_id={result.get('chat', {}).get('id')}, "
                    f"message_id={result.get('message_id')}"
                )
                return True
            log(f"Telegram error {attempt}: {response.status_code} {data.get('description', '')}")
        except (requests.RequestException, ValueError) as exc:
            log(f"Telegram send error {attempt}: {exc}")
        if attempt < 3:
            time.sleep(attempt * 2)
    return False


def main():
    log("Starting BTC TRAP DETECTOR V7.5 — 15m signals + paper exit manager")
    if not BOT_TOKEN or not CHAT_ID:
        raise RuntimeError("Secrets تلگرام ناقص است")

    candles, price, context = get_market()
    analysis = analyze_traps(candles, context)
    analysis["ichimoku"] = get_ichimoku_multi()
    analysis["coingecko_price_usd"] = context.get("coingecko_price_usd")
    analysis["coingecko_vs_binance_pct"] = context.get("coingecko_vs_binance_pct")
    analysis["raw_candidate"] = analysis["candidate"]
    analysis["raw_reasons"] = list(analysis.get("reasons") or [])
    intrabar = detect_intrabar_pressure(price, candles, analysis)
    state = load_state()
    update_prediction_tracker(state, candles, analysis)
    manual = telegram_manual_request(state)
    previous = state.get("confirmed_signal", "WAIT")
    is_new_closed_candle = analysis["candle_time"] > int(state.get("last_candle", 0))

    # Never update hidden LONG/SHORT confirmation state while live entries are locked.
    if LIVE_SIGNALS_ENABLED:
        final_signal, changed = confirm_signal(
            state, analysis["candidate"], analysis["candle_time"]
        )
    else:
        final_signal, changed = "WAIT", False
        state["confirmed_signal"] = "WAIT"
        state["previous_direction"] = "WAIT"
        state["pending_signal"] = "WAIT"
        state["pending_count"] = 0
        state["last_candle"] = max(
            int(state.get("last_candle", 0)), int(analysis["candle_time"])
        )
        analysis["reasons"] = [
            "قفل ایمنی ورود فعال است: بک‌تست خارج از نمونه زیان‌ده بوده؛ این گزارش فقط پایش بازار است"
        ]

    if not is_new_closed_candle and LIVE_SIGNALS_ENABLED:
        analysis["reasons"] = [
            "کندل ۱۵ دقیقه‌ای جدیدی بسته نشده؛ تصمیم تأییدشده قبلی حفظ شده و این گزارش سیگنال ورود تازه نیست"
        ]
        analysis["trap"] = "در انتظار بسته‌شدن کندل ۱۵ دقیقه‌ای جدید"

    elif LIVE_SIGNALS_ENABLED and final_signal == "WAIT" and analysis["candidate"] in ("LONG", "SHORT"):
        analysis["reasons"] = [
            "جهت جدید هنوز تأیید نشده؛ برای جلوگیری از تغییر عجولانه سیگنال صبر کن"
        ]

    position_event = manage_paper_position(state, candles, analysis, final_signal, changed, enabled=LIVE_SIGNALS_ENABLED and is_new_closed_candle)

    now = int(time.time())
    due = now - int(state.get("last_sent_time", 0)) >= REPORT_INTERVAL_SECONDS
    alert_key = intrabar["direction"] + "_" + intrabar["severity"] if intrabar["direction"] != "NONE" else "NONE"
    alert_changed = alert_key != state.get("last_intrabar_alert", "NONE")
    # Keep scheduled Telegram reports on the 15-minute cadence; pressure changes
    # are included in the next report instead of causing extra messages.
    should_send = (manual or changed or due or
                   (position_event is not None and position_event.get("kind") in ("OPEN", "WARNING", "CLOSE")) or
                   os.getenv("GITHUB_EVENT_NAME", "").lower() in ("push", "workflow_dispatch"))

    # Never label a raw research candidate as the final actionable signal.
    # With the safety lock disabled, the final signal remains WAIT.
    report = make_report(price, analysis, final_signal,
                         changed or previous != final_signal, intrabar, position_event)
    log("\n" + report + "\n")

    if should_send:
        if not telegram_send(report):
            raise RuntimeError("ارسال گزارش تلگرام پس از ۳ تلاش ناموفق بود")
        state["last_sent_signal"] = final_signal
        state["last_sent_time"] = now

    state["last_intrabar_alert"] = alert_key
    save_state(state)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        log(f"FATAL: {exc}")
        raise
