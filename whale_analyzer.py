
import os
import json
import time
import base64
import requests
from datetime import datetime, timezone

# ==================================================
# BTC SIGNAL ANALYZER V9.0
# 4H Direction + 1H Confirmation + 15M Entry
# 5M Trade Monitoring + GitHub Persistent State
# ==================================================

BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "").strip()

GITHUB_TOKEN = os.getenv("GITHUB_TOKEN", "").strip()
GITHUB_REPOSITORY = os.getenv("GITHUB_REPOSITORY", "").strip()
GITHUB_BRANCH = os.getenv("GITHUB_REF_NAME", "main").strip()

SYMBOL = "BTCUSDT"
BINANCE = "https://data-api.binance.vision"
STATE_FILE = "signal_state.json"

REQUEST_TIMEOUT = 20
MIN_ENTRY_SCORE = 3

session = requests.Session()
session.headers.update({
    "User-Agent": "BTC-Signal-Analyzer-V9"
})


# ==================================================
# GENERAL
# ==================================================

def now_utc():
    return datetime.now(timezone.utc).strftime(
        "%Y-%m-%d %H:%M:%S UTC"
    )


def log(message):
    print(f"[{now_utc()}] {message}", flush=True)


def safe_float(value, default=0.0):
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


# ==================================================
# TELEGRAM
# ==================================================

def send_telegram(message):
    if not BOT_TOKEN or not CHAT_ID:
        raise RuntimeError(
            "Missing TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID"
        )

    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"

    response = session.post(
        url,
        json={
            "chat_id": CHAT_ID,
            "text": message,
            "disable_web_page_preview": True
        },
        timeout=REQUEST_TIMEOUT
    )

    response.raise_for_status()
    result = response.json()

    if not result.get("ok"):
        raise RuntimeError(
            f"Telegram API error: {result}"
        )

    log("Telegram message sent successfully")


# ==================================================
# GITHUB STATE
# ==================================================

def github_headers():
    if not GITHUB_TOKEN or not GITHUB_REPOSITORY:
        raise RuntimeError(
            "Missing GitHub state configuration"
        )

    return {
        "Authorization": f"Bearer {GITHUB_TOKEN}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28"
    }


def state_url():
    return (
        "https://api.github.com/repos/"
        f"{GITHUB_REPOSITORY}/contents/{STATE_FILE}"
    )


def default_state():
    return {
        "active_trade": None,
        "last_entry_candle": 0,
        "last_report_key": "",
        "last_monitor_candle": 0
    }


def load_state():
    response = session.get(
        state_url(),
        headers=github_headers(),
        params={"ref": GITHUB_BRANCH},
        timeout=REQUEST_TIMEOUT
    )

    if response.status_code == 404:
        log("State file not found. Creating initial state.")
        return default_state(), None

    response.raise_for_status()

    obj = response.json()

    content = base64.b64decode(
        obj["content"]
    ).decode("utf-8")

    state = json.loads(content)

    if not isinstance(state, dict):
        raise RuntimeError("Invalid state file format")

    defaults = default_state()

    for key, value in defaults.items():
        state.setdefault(key, value)

    return state, obj["sha"]


def save_state(state, sha):
    content = json.dumps(
        state,
        ensure_ascii=False,
        indent=2
    )

    encoded = base64.b64encode(
        content.encode("utf-8")
    ).decode("utf-8")

    payload = {
        "message": "Update BTC Signal Analyzer state",
        "content": encoded,
        "branch": GITHUB_BRANCH
    }

    if sha:
        payload["sha"] = sha

    response = session.put(
        state_url(),
        headers=github_headers(),
        json=payload,
        timeout=REQUEST_TIMEOUT
    )

    response.raise_for_status()
    log("GitHub state saved")


# ==================================================
# BINANCE DATA
# ==================================================

def get_json(path, params=None):
    response = session.get(
        BINANCE + path,
        params=params,
        timeout=REQUEST_TIMEOUT
    )

    response.raise_for_status()
    return response.json()


def get_candles(interval, limit=180):
    rows = get_json(
        "/api/v3/klines",
        {
            "symbol": SYMBOL,
            "interval": interval,
            "limit": limit
        }
    )

    current_ms = int(time.time() * 1000)
    candles = []

    for row in rows:
        close_time = int(row[6])

        # Only closed candles
        if close_time >= current_ms:
            continue

        candles.append({
            "time": int(row[0]),
            "close_time": close_time,
            "open": float(row[1]),
            "high": float(row[2]),
            "low": float(row[3]),
            "close": float(row[4]),
            "volume": float(row[5]),
            "buy_volume": float(row[9])
        })

    if len(candles) < 60:
        raise RuntimeError(
            f"Insufficient closed candles for {interval}"
        )

    return candles


def get_live_price():
    data = get_json(
        "/api/v3/ticker/price",
        {"symbol": SYMBOL}
    )

    return float(data["price"])


# ==================================================
# EMA
# ==================================================

def ema(values, period):
    if len(values) < period:
        raise ValueError("Not enough values for EMA")

    result = [None] * len(values)

    current = sum(values[:period]) / period
    result[period - 1] = current

    multiplier = 2.0 / (period + 1)

    for i in range(period, len(values)):
        current = (
            values[i] * multiplier
            + current * (1 - multiplier)
        )
        result[i] = current

    return result


# ==================================================
# RSI
# ==================================================

def rsi(values, period=14):
    if len(values) <= period:
        return 50.0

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
        if avg_gain == 0:
            return 50.0
        return 100.0

    rs = avg_gain / avg_loss
    return 100.0 - (100.0 / (1.0 + rs))


# ==================================================
# MACD
# ==================================================

def macd_histogram(values):
    fast = ema(values, 12)
    slow = ema(values, 26)

    macd_values = []

    for a, b in zip(fast, slow):
        if a is not None and b is not None:
            macd_values.append(a - b)

    if len(macd_values) < 10:
        return 0.0

    signal = ema(macd_values, 9)

    return macd_values[-1] - signal[-1]


# ==================================================
# ATR
# ==================================================

def calculate_atr(candles, period=14):
    ranges = []

    for i in range(1, len(candles)):
        candle = candles[i]
        previous_close = candles[i - 1]["close"]

        true_range = max(
            candle["high"] - candle["low"],
            abs(candle["high"] - previous_close),
            abs(candle["low"] - previous_close)
        )

        ranges.append(true_range)

    if len(ranges) < period:
        return 0.0

    return sum(ranges[-period:]) / period


# ==================================================
# VOLUME DELTA
# ==================================================

def volume_delta(candles, count=20):
    recent = candles[-count:]

    total_volume = sum(
        x["volume"] for x in recent
    )

    buy_volume = sum(
        x["buy_volume"] for x in recent
    )

    if total_volume <= 0:
        return 0.0

    return (
        (2 * buy_volume - total_volume)
        / total_volume
    )


# ==================================================
# TIMEFRAME ANALYSIS
# ==================================================

def analyze_timeframe(candles):
    closes = [x["close"] for x in candles]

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


# ==================================================
# MARKET DIRECTION
# ==================================================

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


# ==================================================
# 15M ENTRY TRIGGER
# ==================================================

def entry_trigger(direction, candles, data):
    current = candles[-1]
    previous = candles[-2]

    score = 0
    price = current["close"]

    if direction == "BUY" and price > data["ema20"]:
        score += 1

    elif direction == "SELL" and price < data["ema20"]:
        score += 1

    if direction == "BUY" and price > previous["close"]:
        score += 1

    elif direction == "SELL" and price < previous["close"]:
        score += 1

    if direction == "BUY" and data["delta"] > 0.03:
        score += 1

    elif direction == "SELL" and data["delta"] < -0.03:
        score += 1

    histogram = macd_histogram(
        [x["close"] for x in candles]
    )

    if direction == "BUY" and histogram > 0:
        score += 1

    elif direction == "SELL" and histogram < 0:
        score += 1

    candle_range = current["high"] - current["low"]

    if candle_range > 0:
        position = (
            current["close"] - current["low"]
        ) / candle_range

        if direction == "BUY" and position >= 0.60:
            score += 1

        elif direction == "SELL" and position <= 0.40:
            score += 1

    return score >= MIN_ENTRY_SCORE, score


# ==================================================
# TRADE PLAN
# ==================================================

def create_signal(direction, candles):
    entry = candles[-1]["close"]
    atr = calculate_atr(candles)

    if atr <= 0:
        raise RuntimeError("Invalid ATR")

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
    if trade["direction"] == "BUY":
        title = "🟢 سیگنال خرید بیت‌کوین"
    else:
        title = "🔴 سیگنال فروش بیت‌کوین"

    return "\n".join([
        "🐋 BTC SIGNAL ANALYZER V9",
        "━━━━━━━━━━━━━━━━━━",
        title,
        "",
        f"قیمت فعلی: {price:.2f}",
        f"قیمت ورود: {trade['entry']:.2f}",
        f"حد ضرر: {trade['stop']:.2f}",
        f"هدف اول: {trade['target1']:.2f}",
        f"هدف دوم: {trade['target2']:.2f}",
        "",
        f"قدرت ورود: {score}/5",
        "تأیید ۴ ساعته: موفق ✅",
        "تأیید ۱ ساعته: موفق ✅",
        "ورود ۱۵ دقیقه: موفق ✅",
        "",
        "⚠️ این فقط سیگنال تحلیلی است؛ سفارش خودکار ثبت نمی‌شود.",
        now_utc()
    ])


# ==================================================
# 5M TRADE MONITOR
# ==================================================

def monitor_trade(trade, candle, opposite):
    direction = trade["direction"]

    high = candle["high"]
    low = candle["low"]

    if direction == "BUY":
        stop_hit = low <= trade["stop"]
        target2_hit = high >= trade["target2"]
        target1_hit = high >= trade["target1"]

    else:
        stop_hit = high >= trade["stop"]
        target2_hit = low <= trade["target2"]
        target1_hit = low <= trade["target1"]

    # Conservative rule:
    # If stop and target are both touched in one candle,
    # assume stop happened first.
    if stop_hit:
        if trade["target1_hit"]:
            return "BREAKEVEN"
        return "STOP"

    if target2_hit:
        return "TARGET2"

    if target1_hit and not trade["target1_hit"]:
        trade["target1_hit"] = True
        trade["stop"] = trade["entry"]
        return "TARGET1"

    if opposite:
        return "REVERSAL"

    return None


def trade_event_message(event, trade, candle):
    price = candle["close"]

    messages = {
        "TARGET1": (
            "🎯 هدف اول لمس شد!\n"
            f"قیمت بسته‌شدن کندل: {price:.2f}\n"
            f"حد ضرر به نقطه ورود منتقل شد: {trade['entry']:.2f}\n"
            "معامله هنوز در حال پیگیری است."
        ),

        "TARGET2": (
            "🏁 هدف دوم لمس شد!\n"
            f"قیمت کندل: {price:.2f}\n"
            "پیگیری سیگنال پایان یافت."
        ),

        "STOP": (
            "🛑 حد ضرر لمس شد!\n"
            f"قیمت کندل: {price:.2f}\n"
            "پیگیری سیگنال پایان یافت."
        ),

        "BREAKEVEN": (
            "🟡 حد سربه‌سر لمس شد!\n"
            f"قیمت کندل: {price:.2f}\n"
            "پیگیری سیگنال پایان یافت."
        ),

        "REVERSAL": (
            "⚠️ تغییر جهت تأییدشده بازار!\n"
            f"قیمت فعلی: {price:.2f}\n"
            "وضعیت معامله را بررسی کن؛ خروج خودکار انجام نشده است."
        )
    }

    return messages.get(event, "")


# ==================================================
# STATUS REPORT
# ==================================================

def status_message(direction, d4, d1, d15,
                   confirmed, triggered, score, price):

    direction_text = {
        "BUY": "🟢 صعودی",
        "SELL": "🔴 نزولی",
        "NEUTRAL": "⚪ خنثی"
    }[direction]

    if direction == "NEUTRAL":
        result = "⚪ بازار جهت قطعی ندارد؛ فعلاً ورود نمی‌کنیم."

    elif not confirmed:
        result = "⏳ تایم یک‌ساعته هنوز جهت ۴ ساعته را تأیید نکرده است."

    elif triggered:
        result = "✅ شرایط ورود ۱۵ دقیقه‌ای تأیید شده است."

    else:
        result = (
            f"⏳ نقطه ورود کامل نیست؛ "
            f"{score}/5 شرط برقرار است."
        )

    return "\n".join([
        "🐋 BTC SIGNAL ANALYZER V9",
        "━━━━━━━━━━━━━━━━━━",
        "📊 گزارش کامل تحلیل بیت‌کوین",
        f"قیمت فعلی: {price:.2f}",
        "",
        f"جهت ۴ ساعته: {direction_text}",
        f"امتیاز ۴ ساعته: {d4['score']}/5",
        f"RSI چهار ساعته: {d4['rsi']:.1f}",
        f"فشار حجم ۴ ساعته: {d4['delta'] * 100:.1f}%",
        "",
        f"امتیاز یک‌ساعته: {d1['score']}/5",
        f"RSI یک‌ساعته: {d1['rsi']:.1f}",
        f"تأیید یک‌ساعته: {'بله ✅' if confirmed else 'خیر ❌'}",
        "",
        f"امتیاز ۱۵ دقیقه: {d15['score']}/5",
        f"قدرت ورود: {score}/5",
        "",
        result,
        "",
        now_utc()
    ])


# ==================================================
# MAIN
# ==================================================

def main():
    log("Starting BTC analyzer V9")

    state, sha = load_state()

    manual = (
        os.getenv("GITHUB_EVENT_NAME", "") == "workflow_dispatch"
    )

    # Get closed candles
    candles4h = get_candles("4h")
    candles1h = get_candles("1h")
    candles15m = get_candles("15m")
    candles5m = get_candles("5m")

    d4 = analyze_timeframe(candles4h)
    d1 = analyze_timeframe(candles1h)
    d15 = analyze_timeframe(candles15m)

    direction = get_main_direction(d4)

    confirmed = (
        direction != "NEUTRAL"
        and confirm_direction(direction, d1)
    )

    price = get_live_price()

    log(
        f"Direction={direction}, "
        f"4H={d4['score']}, "
        f"1H={d1['score']}, "
        f"15M RSI={d15['rsi']:.1f}"
    )

    # ------------------------------------------------
    # EXISTING TRADE
    # ------------------------------------------------

    trade = state.get("active_trade")

    if trade:
        opposite = (
            confirmed
            and direction != trade["direction"]
        )

        latest_5m = candles5m[-1]
        monitor_time = latest_5m["time"]

        last_monitor = int(
            state.get("last_monitor_candle", 0)
        )

        if monitor_time > last_monitor:
            event = monitor_trade(
                trade,
                latest_5m,
                opposite
            )

            state["last_monitor_candle"] = monitor_time

            if event:
                message = trade_event_message(
                    event, trade, latest_5m
                )

                if event == "TARGET1":
                    state["active_trade"] = trade
                else:
                    state["active_trade"] = None

                save_state(state, sha)
                send_telegram(message)
                return

            save_state(state, sha)

        if manual:
            send_telegram(
                "📌 وضعیت معامله فعال BTC\n"
                "━━━━━━━━━━━━━━━━━━\n"
                f"جهت: {trade['direction']}\n"
                f"قیمت فعلی: {price:.2f}\n"
                f"ورود: {trade['entry']:.2f}\n"
                f"حد ضرر: {trade['stop']:.2f}\n"
                f"هدف اول: {trade['target1']:.2f}\n"
                f"هدف دوم: {trade['target2']:.2f}\n"
                "وضعیت: در حال پیگیری"
            )

        return

    # ------------------------------------------------
    # NEW ENTRY CHECK
    # ------------------------------------------------

    triggered = False
    trigger_score = 0

    if confirmed:
        triggered, trigger_score = entry_trigger(
            direction,
            candles15m,
            d15
        )

    candle_time = candles15m[-1]["time"]

    last_entry = int(
        state.get("last_entry_candle", 0)
    )

    already_used = candle_time <= last_entry

    # Same closed 15m candle is checked again
    # until a signal is actually created.
    if confirmed and triggered and not already_used:
        trade = create_signal(
            direction,
            candles15m
        )

        state["active_trade"] = trade
        state["last_entry_candle"] = candle_time
        state["last_monitor_candle"] = 0

        save_state(state, sha)

        send_telegram(
            signal_message(
                trade,
                trigger_score,
                price
            )
        )
        return

    # ------------------------------------------------
    # STATUS REPORT
    # ------------------------------------------------

    message = status_message(
        direction,
        d4,
        d1,
        d15,
        confirmed,
        triggered and not already_used,
        trigger_score,
        price
    )

    if already_used:
        message += (
            "\n\n⚠️ کندل فعلی قبلاً برای سیگنال استفاده شده است."
        )

    report_key = (
        f"{candle_time}|{direction}|{confirmed}|"
        f"{trigger_score}|{triggered}|{already_used}"
    )

    # Manual button always returns a report.
    # Scheduled runs only send changed reports.
    if manual or state.get("last_report_key") != report_key:
        send_telegram(message)

        state["last_report_key"] = report_key
        save_state(state, sha)

    log("Analysis completed successfully")


# ==================================================
# ENTRY POINT
# ==================================================

if __name__ == "__main__":
    try:
        main()

    except Exception as error:
        log(f"FATAL ERROR: {repr(error)}")

        try:
            send_telegram(
                "❌ خطای BTC SIGNAL ANALYZER V9\n"
                "━━━━━━━━━━━━━━━━━━\n"
                f"{repr(error)[:2500]}\n"
                f"{now_utc()}"
            )
        except Exception as telegram_error:
            log(
                f"Could not send error to Telegram: "
                f"{repr(telegram_error)}"
            )

        raise
