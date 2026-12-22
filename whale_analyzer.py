
import os
import time
import json
import base64
import requests
from datetime import datetime, timezone

# ==========================================
# BTC SIGNAL ANALYZER V8
# Persistent trade tracking
# ==========================================

BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")

GITHUB_TOKEN = os.getenv("GITHUB_TOKEN", "")
GITHUB_REPOSITORY = os.getenv("GITHUB_REPOSITORY", "")
GITHUB_BRANCH = os.getenv("GITHUB_REF_NAME", "main")

STATE_FILE = "signal_state.json"

SYMBOL = "BTCUSDT"
BINANCE = "https://data-api.binance.vision"

session = requests.Session()
session.headers.update({
    "User-Agent": "BTC-SIGNAL-ANALYZER-V8"
})


# ==========================================
# TELEGRAM
# ==========================================

def send_telegram(message):
    if not BOT_TOKEN or not CHAT_ID:
        raise ValueError("Telegram settings missing")

    response = session.post(
        f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage",
        json={
            "chat_id": CHAT_ID,
            "text": message
        },
        timeout=20
    )
    response.raise_for_status()

    if not response.json().get("ok"):
        raise RuntimeError("Telegram send failed")


# ==========================================
# GITHUB PERSISTENT STATE
# ==========================================

def github_headers():
    if not GITHUB_TOKEN or not GITHUB_REPOSITORY:
        raise ValueError("GitHub state settings missing")

    return {
        "Authorization": f"Bearer {GITHUB_TOKEN}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28"
    }


def load_state():
    url = (
        f"https://api.github.com/repos/"
        f"{GITHUB_REPOSITORY}/contents/{STATE_FILE}"
    )

    response = session.get(
        url,
        headers=github_headers(),
        params={"ref": GITHUB_BRANCH},
        timeout=20
    )

    if response.status_code == 404:
        return {
            "active_trade": None,
            "last_entry_candle": 0
        }, None

    response.raise_for_status()

    result = response.json()

    content = base64.b64decode(
        result["content"]
    ).decode("utf-8")

    return json.loads(content), result["sha"]


def save_state(state, sha):
    url = (
        f"https://api.github.com/repos/"
        f"{GITHUB_REPOSITORY}/contents/{STATE_FILE}"
    )

    content = json.dumps(
        state,
        ensure_ascii=False,
        indent=2
    )

    encoded = base64.b64encode(
        content.encode("utf-8")
    ).decode("utf-8")

    payload = {
        "message": "Update BTC signal state",
        "content": encoded,
        "branch": GITHUB_BRANCH
    }

    if sha:
        payload["sha"] = sha

    response = session.put(
        url,
        headers=github_headers(),
        json=payload,
        timeout=25
    )

    response.raise_for_status()


# ==========================================
# BINANCE DATA
# ==========================================

def get_json(url, params=None):
    response = session.get(
        url,
        params=params,
        timeout=25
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


def get_live_price():
    data = get_json(
        BINANCE + "/api/v3/ticker/price",
        {"symbol": SYMBOL}
    )
    return float(data["price"])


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

    changes = [
        values[i] - values[i - 1]
        for i in range(1, len(values))
    ]

    gains = [max(x, 0) for x in changes]
    losses = [max(-x, 0) for x in changes]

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
    return 100 - 100 / (1 + rs)


def macd_histogram(values):
    fast = ema(values, 12)
    slow = ema(values, 26)

    macd_values = []

    for a, b in zip(fast, slow):
        if a is None or b is None:
            continue
        macd_values.append(a - b)

    if len(macd_values) < 30:
        return 0

    signal = ema(macd_values, 9)

    return macd_values[-1] - signal[-1]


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

    return (2 * buy - total) / total


# ==========================================
# TIMEFRAME ANALYSIS
# ==========================================

def analyze_timeframe(candles):

    closes = [c["close"] for c in candles]

    ema20 = ema(closes, 20)
    ema50 = ema(closes, 50)

    price = closes[-1]

    e20 = ema20[-1]
    e50 = ema50[-1]
    previous_e20 = ema20[-4]

    current_rsi = rsi(closes)
    delta = volume_delta(candles)

    score = 0

    if price > e20:
        score += 1
    elif price < e20:
        score -= 1

    if e20 > e50:
        score += 1
    elif e20 < e50:
        score -= 1

    if e20 > previous_e20:
        score += 1
    elif e20 < previous_e20:
        score -= 1

    if current_rsi >= 52:
        score += 1
    elif current_rsi <= 48:
        score -= 1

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
# DIRECTION AND CONFIRMATION
# ==========================================

def get_main_direction(data):

    if data["score"] >= 3:
        return "BUY"

    if data["score"] <= -3:
        return "SELL"

    return "NEUTRAL"


def confirm_direction(direction, data):

    if direction == "BUY":
        return data["score"] >= 2

    if direction == "SELL":
        return data["score"] <= -2

    return False


# ==========================================
# 15M ENTRY TRIGGER
# ==========================================

def entry_trigger(direction, candles, data):

    current = candles[-1]
    previous = candles[-2]

    score = 0
    price = current["close"]

    if direction == "BUY":
        if price > data["ema20"]:
            score += 1
    else:
        if price < data["ema20"]:
            score += 1

    if direction == "BUY":
        if current["close"] > previous["close"]:
            score += 1
    else:
        if current["close"] < previous["close"]:
            score += 1

    if direction == "BUY" and data["delta"] > 0.03:
        score += 1

    if direction == "SELL" and data["delta"] < -0.03:
        score += 1

    closes = [c["close"] for c in candles]
    histogram = macd_histogram(closes)

    if direction == "BUY" and histogram > 0:
        score += 1

    if direction == "SELL" and histogram < 0:
        score += 1

    candle_range = current["high"] - current["low"]

    if candle_range > 0:
        position = (
            current["close"] - current["low"]
        ) / candle_range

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

    risk = atr * 1.5

    if direction == "BUY":
        stop = entry - risk
        target1 = entry + risk * 1.5
        target2 = entry + risk * 2.5
    else:
        stop = entry + risk
        target1 = entry - risk * 1.5
        target2 = entry - risk * 2.5

    return {
        "entry": entry,
        "stop": stop,
        "target1": target1,
        "target2": target2
    }


# ==========================================
# NEW SIGNAL
# ==========================================

def create_signal(direction, candles):

    plan = create_trade_plan(direction, candles)

    return {
        "direction": direction,
        "entry": plan["entry"],
        "stop": plan["stop"],
        "target1": plan["target1"],
        "target2": plan["target2"],
        "target1_hit": False,
        "opened_at": int(time.time()),
        "entry_candle": candles[-1]["time"]
    }


def signal_message(trade):

    direction = trade["direction"]

    if direction == "BUY":
        title = "🟢🟢 سیگنال خرید BTC"
    else:
        title = "🔴🔴 سیگنال فروش BTC"

    return "\n".join([
        "🐋 BTC SIGNAL V8",
        "━━━━━━━━━━━━━━━━━━",
        title,
        "",
        f"ورود: {trade['entry']:.2f}",
        f"حد ضرر: {trade['stop']:.2f}",
        f"هدف اول: {trade['target1']:.2f}",
        f"هدف دوم: {trade['target2']:.2f}",
        "",
        "تأیید ۴ ساعته: موفق",
        "تأیید ۱ ساعته: موفق",
        "ورود ۱۵ دقیقه: موفق",
        "",
        "پیگیری معامله فعال شد.",
        datetime.now(timezone.utc).strftime(
            "%Y-%m-%d %H:%M UTC"
        )
    ])


# ==========================================
# ACTIVE TRADE MONITOR
# ==========================================

def monitor_trade(trade, current_price,
                  opposite_confirmed):

    direction = trade["direction"]

    if direction == "BUY":

        if current_price <= trade["stop"]:
            return "STOP"

        if current_price >= trade["target2"]:
            return "TARGET2"

        if current_price >= trade["target1"]:
            if not trade["target1_hit"]:
                trade["target1_hit"] = True
                trade["stop"] = trade["entry"]
                return "TARGET1"

        if opposite_confirmed:
            return "REVERSAL"

    else:

        if current_price >= trade["stop"]:
            return "STOP"

        if current_price <= trade["target2"]:
            return "TARGET2"

        if current_price <= trade["target1"]:
            if not trade["target1_hit"]:
                trade["target1_hit"] = True
                trade["stop"] = trade["entry"]
                return "TARGET1"

        if opposite_confirmed:
            return "REVERSAL"

    return None


def close_message(event, trade, price):

    if event == "TARGET1":
        return (
            "🎯 هدف اول رسید!\n"
            f"قیمت فعلی: {price:.2f}\n"
            f"حد ضرر به نقطه ورود منتقل شد: "
            f"{trade['entry']:.2f}\n"
            "معامله هنوز باز است."
        )

    if event == "TARGET2":
        return (
            "🏁 هدف دوم رسید!\n"
            f"قیمت خروج: {price:.2f}\n"
            "پیگیری معامله پایان یافت."
        )

    if event == "STOP":
        return (
            "🛑 حد ضرر فعال شد!\n"
            f"قیمت خروج: {price:.2f}\n"
            "پیگیری معامله پایان یافت."
        )

    if event == "REVERSAL":
        return (
            "⚠️ تغییر جهت بازار!\n"
            f"قیمت فعلی: {price:.2f}\n"
            "معامله برای خروج دستی هشدار داده شد."
        )

    return ""


# ==========================================
# MAIN
# ==========================================

def main():

    state, sha = load_state()

    candles4h = get_candles("4h")
    candles1h = get_candles("1h")
    candles15m = get_candles("15m")

    data4h = analyze_timeframe(candles4h)
    data1h = analyze_timeframe(candles1h)
    data15m = analyze_timeframe(candles15m)

    direction4h = get_main_direction(data4h)

    opposite_confirmed = (
        direction4h != "NEUTRAL"
        and confirm_direction(
            direction4h, data1h
        )
    )

    current_price = get_live_price()

    trade = state.get("active_trade")

    # --------------------------------------
    # Existing trade: monitor it
    # --------------------------------------

    if trade:

        opposite = (
            opposite_confirmed
            and direction4h != trade["direction"]
        )

        event = monitor_trade(
            trade,
            current_price,
            opposite
        )

        if event:

            message = close_message(
                event,
                trade,
                current_price
            )

            if event == "TARGET1":
                state["active_trade"] = trade
            else:
                state["active_trade"] = None

            save_state(state, sha)
            send_telegram(message)

        return

    # --------------------------------------
    # No active trade: evaluate new candle
    # --------------------------------------

    candle_time = candles15m[-1]["time"]

    if candle_time <= state.get(
        "last_entry_candle", 0
    ):
        return

    # Record this candle to prevent duplicate signals
    state["last_entry_candle"] = candle_time

    if direction4h == "NEUTRAL":
        save_state(state, sha)
        return

    if not confirm_direction(direction4h, data1h):
        save_state(state, sha)
        return

    triggered, trigger_score = entry_trigger(
        direction4h,
        candles15m,
        data15m
    )

    if not triggered:
        save_state(state, sha)
        return

    # --------------------------------------
    # Open tracked signal
    # --------------------------------------

    trade = create_signal(
        direction4h,
        candles15m
    )

    state["active_trade"] = trade

    # Save before notification to avoid duplicates
    save_state(state, sha)

    send_telegram(
        signal_message(trade)
        + f"\nقدرت ورود: {trigger_score}/5"
    )


if __name__ == "__main__":

    try:
        main()

    except Exception as error:

        print("ERROR:", error)

        try:
            send_telegram(
                "❌ خطای BTC SIGNAL V8:\n"
                + str(error)[:1000]
            )
        except Exception:
            pass
