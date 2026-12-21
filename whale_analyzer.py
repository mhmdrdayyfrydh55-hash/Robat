
import os
import time
import requests
from datetime import datetime, timezone

# ==========================================
# BTC SIGNAL ANALYZER V7
# 4H Direction + 1H Smart Confirmation
# + 15M Entry Trigger
# ==========================================

BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")

SYMBOL = "BTCUSDT"
BINANCE = "https://data-api.binance.vision"

session = requests.Session()
session.headers.update({
    "User-Agent": "BTC-SIGNAL-ANALYZER-V7"
})


# ==========================================
# DATA
# ==========================================

def get_json(url, params=None):
    response = session.get(
        url, params=params, timeout=25
    )
    response.raise_for_status()
    return response.json()


def get_candles(interval, limit=150):
    data = get_json(
        BINANCE + "/api/v3/klines",
        {
            "symbol": SYMBOL,
            "interval": interval,
            "limit": limit
        }
    )

    now = int(time.time() * 1000)
    candles = []

    for x in data:
        if int(x[6]) >= now:
            continue

        candles.append({
            "time": int(x[0]),
            "open": float(x[1]),
            "high": float(x[2]),
            "low": float(x[3]),
            "close": float(x[4]),
            "volume": float(x[5]),
            "buy_volume": float(x[9])
        })

    if len(candles) < 60:
        raise ValueError(
            f"Not enough candles: {interval}"
        )

    return candles


# ==========================================
# INDICATORS
# ==========================================

def ema(values, period):
    result = []
    multiplier = 2 / (period + 1)

    current = sum(values[:period]) / period

    for i, value in enumerate(values):
        if i < period - 1:
            result.append(None)
        elif i == period - 1:
            result.append(current)
        else:
            current = (
                value * multiplier
                + current * (1 - multiplier)
            )
            result.append(current)

    return result


def rsi(values, period=14):
    if len(values) <= period:
        return 50

    gains = []
    losses = []

    for i in range(1, len(values)):
        change = values[i] - values[i - 1]
        gains.append(max(change, 0))
        losses.append(max(-change, 0))

    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period

    for i in range(period, len(gains)):
        avg_gain = (
            avg_gain * (period - 1) + gains[i]
        ) / period

        avg_loss = (
            avg_loss * (period - 1) + losses[i]
        ) / period

    if avg_loss == 0:
        return 100

    rs = avg_gain / avg_loss
    return 100 - (100 / (1 + rs))


def macd_histogram(values):
    fast = ema(values, 12)
    slow = ema(values, 26)

    macd_values = []

    for a, b in zip(fast, slow):
        if a is None or b is None:
            macd_values.append(None)
        else:
            macd_values.append(a - b)

    valid = [x for x in macd_values if x is not None]

    if len(valid) < 30:
        return 0

    signal = ema(valid, 9)

    return valid[-1] - signal[-1]


def calculate_atr(candles, period=14):
    ranges = []

    for i in range(1, len(candles)):
        c = candles[i]
        previous_close = candles[i - 1]["close"]

        tr = max(
            c["high"] - c["low"],
            abs(c["high"] - previous_close),
            abs(c["low"] - previous_close)
        )

        ranges.append(tr)

    if len(ranges) < period:
        return 0

    return sum(ranges[-period:]) / period


def volume_delta(candles, count=20):
    recent = candles[-count:]

    total = sum(c["volume"] for c in recent)
    buy = sum(c["buy_volume"] for c in recent)

    if total <= 0:
        return 0

    sell = total - buy

    return (buy - sell) / total


# ==========================================
# TIMEFRAME SCORING
# ==========================================

def analyze_timeframe(candles):

    closes = [c["close"] for c in candles]

    ema20 = ema(closes, 20)
    ema50 = ema(closes, 50)

    current = candles[-1]
    price = current["close"]

    e20 = ema20[-1]
    e50 = ema50[-1]

    previous_e20 = ema20[-4]

    current_rsi = rsi(closes)
    delta = volume_delta(candles)

    score = 0

    # Price vs EMA20
    if price > e20:
        score += 1
    elif price < e20:
        score -= 1

    # EMA trend
    if e20 > e50:
        score += 1
    elif e20 < e50:
        score -= 1

    # EMA slope
    if e20 > previous_e20:
        score += 1
    elif e20 < previous_e20:
        score -= 1

    # RSI momentum
    if current_rsi >= 52:
        score += 1
    elif current_rsi <= 48:
        score -= 1

    # Volume Delta
    if delta >= 0.03:
        score += 1
    elif delta <= -0.03:
        score -= 1

    return {
        "score": score,
        "price": price,
        "rsi": current_rsi,
        "delta": delta,
        "ema20": e20,
        "ema50": e50
    }


# ==========================================
# 4H MAIN DIRECTION
# ==========================================

def get_main_direction(data):

    score = data["score"]

    if score >= 3:
        return "BUY"

    if score <= -3:
        return "SELL"

    return "NEUTRAL"


# ==========================================
# 1H SMART CONFIRMATION
# ==========================================

def confirm_direction(direction, data):

    score = data["score"]

    if direction == "BUY":
        return score >= 2

    if direction == "SELL":
        return score <= -2

    return False


# ==========================================
# 15M ENTRY TRIGGER
# ==========================================

def entry_trigger(direction, candles, data):

    current = candles[-1]
    previous = candles[-2]

    score = 0

    price = current["close"]

    # EMA20
    if direction == "BUY":
        if price > data["ema20"]:
            score += 1
    else:
        if price < data["ema20"]:
            score += 1

    # Price momentum
    if direction == "BUY":
        if current["close"] > previous["close"]:
            score += 1
    else:
        if current["close"] < previous["close"]:
            score += 1

    # Volume Delta
    if direction == "BUY":
        if data["delta"] > 0.03:
            score += 1
    else:
        if data["delta"] < -0.03:
            score += 1

    # MACD
    closes = [c["close"] for c in candles]
    histogram = macd_histogram(closes)

    if direction == "BUY" and histogram > 0:
        score += 1

    if direction == "SELL" and histogram < 0:
        score += 1

    # Candle close position
    candle_range = current["high"] - current["low"]

    if candle_range > 0:
        position = (
            (current["close"] - current["low"])
            / candle_range
        )

        if direction == "BUY" and position >= 0.60:
            score += 1

        if direction == "SELL" and position <= 0.40:
            score += 1

    return score >= 3, score


# ==========================================
# TRADE PLAN
# ==========================================

def create_trade_plan(direction, candles):

    entry = candles[-1]["close"]
    atr = calculate_atr(candles)

    if atr <= 0:
        raise ValueError("ATR unavailable")

    risk_distance = atr * 1.5

    if direction == "BUY":

        stop = entry - risk_distance
        target1 = entry + risk_distance * 1.5
        target2 = entry + risk_distance * 2.5

    else:

        stop = entry + risk_distance
        target1 = entry - risk_distance * 1.5
        target2 = entry - risk_distance * 2.5

    return {
        "entry": entry,
        "stop": stop,
        "target1": target1,
        "target2": target2
    }


# ==========================================
# MAIN ANALYSIS
# ==========================================

def build_report():

    candles4h = get_candles("4h")
    candles1h = get_candles("1h")
    candles15m = get_candles("15m")

    data4h = analyze_timeframe(candles4h)
    data1h = analyze_timeframe(candles1h)
    data15m = analyze_timeframe(candles15m)

    direction = get_main_direction(data4h)

    lines = [
        "🐋 BTC SIGNAL ANALYZER V7",
        "━━━━━━━━━━━━━━━━━━",
        "📊 تحلیل چند تایم‌فریمی BTCUSDT",
        ""
    ]

    # 4H
    if direction == "BUY":
        lines.append("🟢 ۴ ساعته: صعودی")
    elif direction == "SELL":
        lines.append("🔴 ۴ ساعته: نزولی")
    else:
        lines.append("⚪ ۴ ساعته: خنثی")

    # 1H
    confirmed = confirm_direction(direction, data1h)

    if direction == "NEUTRAL":
        lines.append("⚪ ۱ ساعته: بدون جهت اصلی")
    elif confirmed:
        lines.append("✅ ۱ ساعته: تأیید جهت")
    else:
        lines.append("⚠️ ۱ ساعته: تأیید نشده")

    # 15M
    triggered = False
    trigger_score = 0

    if direction != "NEUTRAL" and confirmed:

        triggered, trigger_score = entry_trigger(
            direction,
            candles15m,
            data15m
        )

    lines.append("")

    if direction == "NEUTRAL":

        lines.append("⚪ سیگنال: فعلاً بدون جهت")

    elif not confirmed:

        lines.append("🟡 سیگنال: منتظر تأیید ۱ ساعته")

    elif not triggered:

        lines.append("🟡 سیگنال: منتظر نقطه ورود ۱۵ دقیقه")

    else:

        plan = create_trade_plan(
            direction,
            candles15m
        )

        if direction == "BUY":

            lines.extend([
                "🟢🟢 سیگنال خرید BTC",
                "",
                f"ورود پیشنهادی: {plan['entry']:.2f}",
                f"حد ضرر: {plan['stop']:.2f}",
                f"هدف اول: {plan['target1']:.2f}",
                f"هدف دوم: {plan['target2']:.2f}"
            ])

        else:

            lines.extend([
                "🔴🔴 سیگنال فروش BTC",
                "",
                f"ورود پیشنهادی: {plan['entry']:.2f}",
                f"حد ضرر: {plan['stop']:.2f}",
                f"هدف اول: {plan['target1']:.2f}",
                f"هدف دوم: {plan['target2']:.2f}"
            ])

        lines.extend([
            "",
            f"قدرت تأیید ورود: {trigger_score}/5"
        ])

    lines.extend([
        "",
        "━━━━━━━━━━━━━━━━━━",
        f"RSI 4H: {data4h['rsi']:.1f}",
        f"RSI 1H: {data1h['rsi']:.1f}",
        f"RSI 15M: {data15m['rsi']:.1f}",
        "",
        "منبع داده: Binance",
        "کندل‌ها: بسته‌شده",
        datetime.now(timezone.utc).strftime(
            "%Y-%m-%d %H:%M UTC"
        )
    ])

    return "\n".join(lines)


# ==========================================
# TELEGRAM
# ==========================================

def send_telegram(message):

    if not BOT_TOKEN or not CHAT_ID:
        raise ValueError("Telegram settings missing")

    url = (
        f"https://api.telegram.org/bot"
        f"{BOT_TOKEN}/sendMessage"
    )

    response = session.post(
        url,
        json={
            "chat_id": CHAT_ID,
            "text": message
        },
        timeout=20
    )

    response.raise_for_status()

    result = response.json()

    if not result.get("ok"):
        raise RuntimeError("Telegram send failed")


# ==========================================
# RUN
# ==========================================

if __name__ == "__main__":

    try:

        report = build_report()

        print(report)

        send_telegram(report)

        print("V7 report sent successfully")

    except Exception as error:

        print("ERROR:", error)

        try:
            send_telegram(
                "❌ خطای BTC SIGNAL V7:\n"
                + str(error)[:1000]
            )
        except Exception:
            pass
