
import os
import time
import json
import base64
import requests
from datetime import datetime, timezone

# ==========================================
# BTC SIGNAL ANALYZER V9
# ==========================================

BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")

GITHUB_TOKEN = os.getenv("GITHUB_TOKEN", "")
GITHUB_REPOSITORY = os.getenv("GITHUB_REPOSITORY", "")
GITHUB_BRANCH = os.getenv("GITHUB_REF_NAME", "main")

SYMBOL = "BTCUSDT"
BINANCE = "https://data-api.binance.vision"
STATE_FILE = "signal_state.json"

S = requests.Session()
S.headers.update({"User-Agent": "BTC-Signal-Analyzer-V9"})


# ==========================================
# TELEGRAM
# ==========================================

def send_telegram(message):
    if not BOT_TOKEN or not CHAT_ID:
        raise ValueError("TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID missing")

    r = S.post(
        f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage",
        json={"chat_id": CHAT_ID, "text": message},
        timeout=20
    )
    r.raise_for_status()

    result = r.json()
    if not result.get("ok"):
        raise RuntimeError(str(result))


# ==========================================
# GITHUB STATE
# ==========================================

def github_headers():
    if not GITHUB_TOKEN or not GITHUB_REPOSITORY:
        raise ValueError("GitHub token or repository missing")

    return {
        "Authorization": f"Bearer {GITHUB_TOKEN}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28"
    }


def state_url():
    return (
        f"https://api.github.com/repos/"
        f"{GITHUB_REPOSITORY}/contents/{STATE_FILE}"
    )


def load_state():
    default = {
        "active_trade": None,
        "last_entry_candle": 0,
        "last_report_key": ""
    }

    r = S.get(
        state_url(),
        headers=github_headers(),
        params={"ref": GITHUB_BRANCH},
        timeout=20
    )

    if r.status_code == 404:
        return default, None

    r.raise_for_status()

    obj = r.json()
    raw = base64.b64decode(obj["content"]).decode("utf-8")
    state = json.loads(raw)

    for k, v in default.items():
        state.setdefault(k, v)

    return state, obj["sha"]


def save_state(state, sha):
    content = json.dumps(
        state, ensure_ascii=False, indent=2
    )

    encoded = base64.b64encode(
        content.encode("utf-8")
    ).decode("utf-8")

    payload = {
        "message": "Update BTC analyzer state",
        "content": encoded,
        "branch": GITHUB_BRANCH
    }

    if sha:
        payload["sha"] = sha

    r = S.put(
        state_url(),
        headers=github_headers(),
        json=payload,
        timeout=25
    )
    r.raise_for_status()


# ==========================================
# BINANCE DATA
# ==========================================

def get_json(path, params=None):
    r = S.get(
        BINANCE + path,
        params=params,
        timeout=25
    )
    r.raise_for_status()
    return r.json()


def get_candles(interval, limit=150):
    rows = get_json(
        "/api/v3/klines",
        {
            "symbol": SYMBOL,
            "interval": interval,
            "limit": limit
        }
    )

    now = int(time.time() * 1000)
    result = []

    for x in rows:
        if int(x[6]) >= now:
            continue

        result.append({
            "time": int(x[0]),
            "open": float(x[1]),
            "high": float(x[2]),
            "low": float(x[3]),
            "close": float(x[4]),
            "volume": float(x[5]),
            "buy_volume": float(x[9])
        })

    if len(result) < 60:
        raise ValueError(f"Not enough candles: {interval}")

    return result


def get_live_price():
    data = get_json(
        "/api/v3/ticker/price",
        {"symbol": SYMBOL}
    )
    return float(data["price"])


# ==========================================
# INDICATORS
# ==========================================

def ema(values, period):
    result = [None] * len(values)

    if len(values) < period:
        return result

    current = sum(values[:period]) / period
    result[period - 1] = current
    multiplier = 2 / (period + 1)

    for i in range(period, len(values)):
        current = (
            values[i] * multiplier
            + current * (1 - multiplier)
        )
        result[i] = current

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

    macd = []

    for a, b in zip(fast, slow):
        if a is not None and b is not None:
            macd.append(a - b)

    if len(macd) < 10:
        return 0

    signal = ema(macd, 9)

    if signal[-1] is None:
        return 0

    return macd[-1] - signal[-1]


def calculate_atr(candles, period=14):
    ranges = []

    for i in range(1, len(candles)):
        c = candles[i]
        prev = candles[i - 1]["close"]

        ranges.append(max(
            c["high"] - c["low"],
            abs(c["high"] - prev),
            abs(c["low"] - prev)
        ))

    if len(ranges) < period:
        return 0

    return sum(ranges[-period:]) / period


def volume_delta(candles, count=20):
    recent = candles[-count:]

    total = sum(x["volume"] for x in recent)
    buy = sum(x["buy_volume"] for x in recent)

    if total <= 0:
        return 0

    return (2 * buy - total) / total


# ==========================================
# TIMEFRAME ANALYSIS
# ==========================================

def analyze_timeframe(candles):
    closes = [x["close"] for x in candles]

    e20 = ema(closes, 20)
    e50 = ema(closes, 50)

    price = closes[-1]
    current_rsi = rsi(closes)
    delta = volume_delta(candles)

    score = 0

    if price > e20[-1]:
        score += 1
    elif price < e20[-1]:
        score -= 1

    if e20[-1] > e50[-1]:
        score += 1
    elif e20[-1] < e50[-1]:
        score -= 1

    if e20[-1] > e20[-4]:
        score += 1
    elif e20[-1] < e20[-4]:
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
        "ema20": e20[-1],
        "ema50": e50[-1]
    }


# ==========================================
# DIRECTION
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
# 15 MINUTE ENTRY
# ==========================================

def entry_trigger(direction, candles, data):
    current = candles[-1]
    previous = candles[-2]

    score = 0
    price = current["close"]

    if direction == "BUY" and price > data["ema20"]:
        score += 1

    if direction == "SELL" and price < data["ema20"]:
        score += 1

    if direction == "BUY" and price > previous["close"]:
        score += 1

    if direction == "SELL" and price < previous["close"]:
        score += 1

    if direction == "BUY" and data["delta"] > 0.03:
        score += 1

    if direction == "SELL" and data["delta"] < -0.03:
        score += 1

    closes = [x["close"] for x in candles]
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

def create_signal(direction, candles):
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
        "direction": direction,
        "entry": entry,
        "stop": stop,
        "target1": target1,
        "target2": target2,
        "target1_hit": False,
        "opened_at": int(time.time()),
        "entry_candle": candles[-1]["time"]
    }


def signal_message(trade, score, price):
    title = (
        "🟢 سیگنال خرید BTC"
        if trade["direction"] == "BUY"
        else "🔴 سیگنال فروش BTC"
    )

    return "\n".join([
        "🐋 BTC SIGNAL ANALYZER V9",
        "━━━━━━━━━━━━━━━━━━",
        title,
        f"قیمت فعلی: {price:.2f}",
        f"قیمت ورود: {trade['entry']:.2f}",
        f"حد ضرر: {trade['stop']:.2f}",
        f"هدف اول: {trade['target1']:.2f}",
        f"هدف دوم: {trade['target2']:.2f}",
        f"قدرت ورود: {score}/5",
        "تأیید ۴ ساعته: موفق",
        "تأیید ۱ ساعته: موفق",
        "ورود ۱۵ دقیقه: موفق",
        "پیگیری معامله فعال شد.",
        datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    ])


# ==========================================
# TRADE MONITOR
# ==========================================

def monitor_trade(trade, price, opposite):
    direction = trade["direction"]

    if direction == "BUY":
        if price <= trade["stop"]:
            return "BREAKEVEN" if trade["target1_hit"] else "STOP"

        if price >= trade["target2"]:
            return "TARGET2"

        if price >= trade["target1"] and not trade["target1_hit"]:
            trade["target1_hit"] = True
            trade["stop"] = trade["entry"]
            return "TARGET1"

    else:
        if price >= trade["stop"]:
            return "BREAKEVEN" if trade["target1_hit"] else "STOP"

        if price <= trade["target2"]:
            return "TARGET2"

        if price <= trade["target1"] and not trade["target1_hit"]:
            trade["target1_hit"] = True
            trade["stop"] = trade["entry"]
            return "TARGET1"

    if opposite:
        return "REVERSAL"

    return None


def trade_event_message(event, trade, price):
    messages = {
        "TARGET1": (
            "🎯 هدف اول لمس شد.\n"
            f"قیمت: {price:.2f}\n"
            f"حد ضرر به نقطه ورود منتقل شد: {trade['entry']:.2f}\n"
            "معامله هنوز در حال پیگیری است."
        ),
        "TARGET2": (
            "🏁 هدف دوم لمس شد.\n"
            f"قیمت: {price:.2f}\n"
            "پیگیری سیگنال پایان یافت."
        ),
        "STOP": (
            "🛑 حد ضرر لمس شد.\n"
            f"قیمت: {price:.2f}\n"
            "پیگیری سیگنال پایان یافت."
        ),
        "BREAKEVEN": (
            "🟡 حد سربه‌سر لمس شد.\n"
            f"قیمت: {price:.2f}\n"
            "پیگیری سیگنال پایان یافت."
        ),
        "REVERSAL": (
            "⚠️ جهت بازار تغییر کرده است.\n"
            f"قیمت: {price:.2f}\n"
            "وضعیت معامله را بررسی کن و در صورت نیاز دستی خارج شو."
        )
    }

    return messages.get(event, "")


# ==========================================
# STATUS REPORT
# ==========================================

def status_message(direction, d4, d1, confirmed,
                   trigger_score, triggered, price):

    direction_text = {
        "BUY": "🟢 صعودی",
        "SELL": "🔴 نزولی",
        "NEUTRAL": "⚪ خنثی"
    }[direction]

    if direction == "NEUTRAL":
        result = "⚪ بازار جهت مشخصی ندارد؛ فعلاً ورود نمی‌کنیم."
    elif not confirmed:
        result = "⏳ تایم یک‌ساعته هنوز جهت بازار را تأیید نکرده است."
    elif triggered:
        result = "✅ شرایط ورود تأیید شده است."
    else:
        result = (
            f"⏳ نقطه ورود کامل نیست؛ "
            f"قدرت ورود {trigger_score}/5 است."
        )

    return "\n".join([
        "🐋 BTC SIGNAL ANALYZER V9",
        "━━━━━━━━━━━━━━━━━━",
        "📊 گزارش تحلیل بیت‌کوین",
        f"قیمت فعلی: {price:.2f}",
        "",
        f"جهت ۴ ساعته: {direction_text}",
        f"امتیاز ۴ ساعته: {d4['score']}/5",
        f"RSI چهار ساعته: {d4['rsi']:.1f}",
        "",
        f"امتیاز یک‌ساعته: {d1['score']}/5",
        f"RSI یک‌ساعته: {d1['rsi']:.1f}",
        "تأیید یک‌ساعته: " + ("بله ✅" if confirmed else "خیر ❌"),
        "",
        f"قدرت ورود ۱۵ دقیقه: {trigger_score}/5",
        "",
        result,
        "",
        datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    ])


# ==========================================
# MAIN
# ==========================================

def main():
    state, sha = load_state()

    candles4h = get_candles("4h")
    candles1h = get_candles("1h")
    candles15m = get_candles("15m")

    d4 = analyze_timeframe(candles4h)
    d1 = analyze_timeframe(candles1h)
    d15 = analyze_timeframe(candles15m)

    direction = get_main_direction(d4)
    confirmed = (
        direction != "NEUTRAL"
        and confirm_direction(direction, d1)
    )

    price = get_live_price()
    manual = os.getenv("GITHUB_EVENT_NAME") == "workflow_dispatch"

    trade = state.get("active_trade")

    # Existing trade monitoring
    if trade:
        opposite = (
            confirmed and direction != trade["direction"]
        )

        event = monitor_trade(trade, price, opposite)

        if event:
            send_telegram(
                trade_event_message(event, trade, price)
            )

            if event == "TARGET1":
                state["active_trade"] = trade
            else:
                state["active_trade"] = None

            save_state(state, sha)
            return

        if manual:
            send_telegram(
                "📌 معامله فعال BTC\n"
                f"جهت: {trade['direction']}\n"
                f"قیمت فعلی: {price:.2f}\n"
                f"ورود: {trade['entry']:.2f}\n"
                f"حد ضرر: {trade['stop']:.2f}\n"
                f"هدف اول: {trade['target1']:.2f}\n"
                f"هدف دوم: {trade['target2']:.2f}\n"
                "وضعیت: در حال پیگیری"
            )
        return

    # Evaluate entry without prematurely marking candle used
    triggered = False
    trigger_score = 0

    if confirmed:
        triggered, trigger_score = entry_trigger(
            direction, candles15m, d15
        )

    candle_time = candles15m[-1]["time"]
    already_used = (
        candle_time <= state.get("last_entry_candle", 0)
    )

    if confirmed and triggered and not already_used:
        trade = create_signal(direction, candles15m)

        state["active_trade"] = trade
        state["last_entry_candle"] = candle_time

        save_state(state, sha)

        send_telegram(
            signal_message(trade, trigger_score, price)
        )
        return

    # Always report on manual run; avoid duplicate scheduled reports
    message = status_message(
        direction, d4, d1, confirmed,
        trigger_score, triggered and not already_used, price
    )

    if already_used:
        message += "\n\n⚠️ این کندل قبلاً برای سیگنال استفاده شده است."

    report_key = (
        f"{candle_time}-{direction}-{confirmed}-"
        f"{trigger_score}-{triggered}-{already_used}"
    )

    if manual or state.get("last_report_key") != report_key:
        send_telegram(message)
        state["last_report_key"] = report_key
        save_state(state, sha)


# ==========================================
# START
# ==========================================

if __name__ == "__main__":
    try:
        main()

    except Exception as error:
        print("ERROR:", repr(error))

        try:
            send_telegram(
                "❌ خطای BTC SIGNAL ANALYZER V9\n"
                + repr(error)[:1000]
            )
        except Exception as telegram_error:
            print("TELEGRAM ERROR:", repr(telegram_error))
