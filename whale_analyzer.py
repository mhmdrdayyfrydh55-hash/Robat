import os
import json
import time
import math
import html
import base64
import requests
from datetime import datetime, timezone

# =========================================================
# BTC INTELLIGENCE 5M V3.1
# Binance Spot + Bitget Futures + CoinGecko + Telegram
# =========================================================

BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "").strip()
CG_KEY = os.getenv("COINGECKO_DEMO_API_KEY", "").strip()

GITHUB_TOKEN = os.getenv("GITHUB_TOKEN", "").strip()
GITHUB_REPOSITORY = os.getenv("GITHUB_REPOSITORY", "").strip()
GITHUB_REF_NAME = os.getenv("GITHUB_REF_NAME", "main").strip()

SYMBOL = "BTCUSDT"
BINANCE_BASE = "https://data-api.binance.vision"
BITGET_BASE = "https://api.bitget.com"
COINGECKO_BASE = "https://api.coingecko.com/api/v3"

TIMEFRAMES = {
    "5m": {"weight": 1.0, "label": "۵ دقیقه"},
    "15m": {"weight": 1.5, "label": "۱۵ دقیقه"},
    "1h": {"weight": 2.0, "label": "۱ ساعت"},
    "4h": {"weight": 2.5, "label": "۴ ساعت"},
}

LONG_THRESHOLD = 7
SHORT_THRESHOLD = -7
INITIAL_CONFIRMATIONS = 2
REVERSAL_CONFIRMATIONS = 3
REPORT_INTERVAL_SECONDS = 1800

STATE_PATH = "signal_state.json"
TIMEOUT = 15

SESSION = requests.Session()
SESSION.headers.update({
    "User-Agent": "BTC-Intelligence-5M/3.1",
    "Accept": "application/json",
})


# =========================================================
# GENERAL HELPERS
# =========================================================

def log(message):
    print(str(message), flush=True)


def safe_float(value, default=None):
    try:
        result = float(value)
        if math.isfinite(result):
            return result
    except (TypeError, ValueError):
        pass
    return default


def get_json(url, params=None, headers=None):
    response = SESSION.get(
        url,
        params=params,
        headers=headers,
        timeout=TIMEOUT
    )
    response.raise_for_status()
    return response.json()


def fmt_price(value):
    if value is None:
        return "ناموجود"
    return f"{value:,.2f}"


def fmt_percent(value, digits=3):
    if value is None:
        return "ناموجود"
    return f"{value * 100:+.{digits}f}%"


def utc_now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


# =========================================================
# TELEGRAM
# =========================================================

def telegram_send(message):
    if not BOT_TOKEN:
        log("TELEGRAM ERROR: Secret TELEGRAM_BOT_TOKEN is empty.")
        return False

    if not CHAT_ID:
        log("TELEGRAM ERROR: Secret TELEGRAM_CHAT_ID is empty.")
        return False

    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"

    payload = {
        "chat_id": CHAT_ID,
        "text": message,
        "disable_web_page_preview": True,
    }

    for attempt in range(1, 4):
        try:
            response = SESSION.post(
                url,
                json=payload,
                timeout=20
            )

            try:
                result = response.json()
            except ValueError:
                result = {}

            if response.status_code == 200 and result.get("ok") is True:
                log("TELEGRAM: Message sent successfully.")
                return True

            error_description = result.get(
                "description",
                response.text[:500]
            )

            log(
                f"TELEGRAM ERROR attempt {attempt}: "
                f"HTTP {response.status_code} - {error_description}"
            )

        except requests.RequestException as exc:
            log(f"TELEGRAM NETWORK ERROR attempt {attempt}: {exc}")

        if attempt < 3:
            time.sleep(2 * attempt)

    log("TELEGRAM FAILED: All attempts were unsuccessful.")
    return False


# =========================================================
# BINANCE SPOT DATA
# =========================================================

def get_binance_price():
    data = get_json(
        f"{BINANCE_BASE}/api/v3/ticker/price",
        {"symbol": SYMBOL}
    )
    price = safe_float(data.get("price"))
    if price is None:
        raise RuntimeError("Binance returned an invalid BTC price.")
    return price


def get_candles(interval, limit=210):
    data = get_json(
        f"{BINANCE_BASE}/api/v3/klines",
        {
            "symbol": SYMBOL,
            "interval": interval,
            "limit": limit,
        }
    )

    if not isinstance(data, list) or len(data) < 100:
        raise RuntimeError(f"Insufficient Binance candles for {interval}")

    # The last candle may still be open. Exclude it.
    closed = data[:-1]

    candles = []
    for row in closed:
        candles.append({
            "time": int(row[0]),
            "open": safe_float(row[1]),
            "high": safe_float(row[2]),
            "low": safe_float(row[3]),
            "close": safe_float(row[4]),
            "volume": safe_float(row[5], 0.0),
            "taker_buy_volume": safe_float(row[9], 0.0),
        })

    return candles


# =========================================================
# TECHNICAL INDICATORS
# =========================================================

def ema(values, period):
    if len(values) < period:
        return None

    multiplier = 2.0 / (period + 1.0)
    current = sum(values[:period]) / period

    for value in values[period:]:
        current = (value * multiplier) + (current * (1 - multiplier))

    return current


def rsi(values, period=14):
    if len(values) < period + 1:
        return None

    gains = []
    losses = []

    for i in range(1, len(values)):
        change = values[i] - values[i - 1]
        gains.append(max(change, 0.0))
        losses.append(max(-change, 0.0))

    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period

    for i in range(period, len(gains)):
        avg_gain = ((avg_gain * (period - 1)) + gains[i]) / period
        avg_loss = ((avg_loss * (period - 1)) + losses[i]) / period

    if avg_loss == 0:
        return 100.0

    rs = avg_gain / avg_loss
    return 100 - (100 / (1 + rs))


def atr(candles, period=14):
    if len(candles) < period + 1:
        return None

    ranges = []

    for i in range(1, len(candles)):
        current = candles[i]
        previous_close = candles[i - 1]["close"]

        tr = max(
            current["high"] - current["low"],
            abs(current["high"] - previous_close),
            abs(current["low"] - previous_close),
        )
        ranges.append(tr)

    return sum(ranges[-period:]) / period


def macd_direction(values):
    if len(values) < 40:
        return 0

    fast = ema(values, 12)
    slow = ema(values, 26)

    if fast is None or slow is None:
        return 0

    macd_now = fast - slow

    previous_values = values[:-1]
    fast_prev = ema(previous_values, 12)
    slow_prev = ema(previous_values, 26)

    if fast_prev is None or slow_prev is None:
        return 0

    macd_prev = fast_prev - slow_prev

    if macd_now > macd_prev and macd_now > 0:
        return 1
    if macd_now < macd_prev and macd_now < 0:
        return -1

    return 0


def analyze_timeframe(interval):
    candles = get_candles(interval)
    closes = [c["close"] for c in candles]

    last = candles[-1]
    previous = candles[-2]

    ema20 = ema(closes, 20)
    ema50 = ema(closes, 50)
    ema200 = ema(closes, 200)
    rsi_value = rsi(closes)
    atr_value = atr(candles)
    macd_value = macd_direction(closes)

    if None in (ema20, ema50, ema200, rsi_value, atr_value):
        raise RuntimeError(f"Indicator calculation failed for {interval}")

    score = 0

    # Trend structure
    if ema20 > ema50:
        score += 1
    elif ema20 < ema50:
        score -= 1

    if ema50 > ema200:
        score += 1
    elif ema50 < ema200:
        score -= 1

    # Price position
    if last["close"] > ema20:
        score += 1
    elif last["close"] < ema20:
        score -= 1

    # RSI momentum
    if rsi_value >= 55:
        score += 1
    elif rsi_value <= 45:
        score -= 1

    # MACD momentum
    score += macd_value

    # Last closed candle pressure
    candle_range = max(last["high"] - last["low"], 1e-12)
    candle_position = (
        (last["close"] - last["low"]) / candle_range
    )

    if candle_position >= 0.70 and last["close"] > last["open"]:
        score += 1
    elif candle_position <= 0.30 and last["close"] < last["open"]:
        score -= 1

    # Volume confirmation
    recent_volumes = [c["volume"] for c in candles[-21:-1]]
    average_volume = (
        sum(recent_volumes) / len(recent_volumes)
        if recent_volumes else 0
    )

    volume_ratio = (
        last["volume"] / average_volume
        if average_volume > 0 else 0
    )

    # Binance taker buy volume ratio on the last closed candle
    taker_ratio = (
        last["taker_buy_volume"] / last["volume"]
        if last["volume"] > 0 else None
    )

    if volume_ratio >= 1.15 and taker_ratio is not None:
        if taker_ratio >= 0.56:
            score += 1
        elif taker_ratio <= 0.44:
            score -= 1

    if score >= 2:
        direction = "صعودی"
    elif score <= -2:
        direction = "نزولی"
    else:
        direction = "خنثی / ضعیف"

    return {
        "score": score,
        "direction": direction,
        "close": last["close"],
        "ema20": ema20,
        "ema50": ema50,
        "ema200": ema200,
        "rsi": rsi_value,
        "atr": atr_value,
        "volume_ratio": volume_ratio,
        "taker_ratio": taker_ratio,
        "last_candle_time": last["time"],
        "previous_candle_time": previous["time"],
    }


# =========================================================
# BITGET PUBLIC FUTURES DATA
# =========================================================

def bitget_request(path, params):
    data = get_json(
        f"{BITGET_BASE}{path}",
        params
    )

    if not isinstance(data, dict) or data.get("code") != "00000":
        raise RuntimeError(
            f"Bitget API error: {str(data)[:300]}"
        )

    return data.get("data")


def get_bitget_funding():
    data = bitget_request(
        "/api/v3/market/current-fund-rate",
        {
            "category": "USDT-FUTURES",
            "symbol": SYMBOL,
        }
    )

    if not isinstance(data, list) or not data:
        return None

    return safe_float(data[0].get("fundingRate"))


def get_bitget_open_interest():
    data = bitget_request(
        "/api/v3/market/open-interest",
        {
            "category": "USDT-FUTURES",
            "symbol": SYMBOL,
        }
    )

    rows = data.get("list", []) if isinstance(data, dict) else []
    if not rows:
        return None

    return safe_float(rows[0].get("openInterest"))


def get_bitget_oi_change():
    data = bitget_request(
        "/api/v3/market/open-interest-history",
        {
            "symbol": SYMBOL,
            "period": "5m",
        }
    )

    rows = data.get("list", []) if isinstance(data, dict) else []
    if len(rows) < 2:
        return None

    rows = sorted(
        rows,
        key=lambda row: int(row.get("timestamp", 0))
    )

    old_value = safe_float(rows[-2].get("openInterest"))
    new_value = safe_float(rows[-1].get("openInterest"))

    if old_value is None or new_value is None or old_value == 0:
        return None

    return (new_value - old_value) / old_value


def get_bitget_taker_ratio():
    data = bitget_request(
        "/api/v3/market/fills",
        {
            "category": "USDT-FUTURES",
            "symbol": SYMBOL,
            "limit": "100",
        }
    )

    if not isinstance(data, list) or not data:
        return None

    buy_volume = 0.0
    sell_volume = 0.0

    for trade in data:
        size = safe_float(trade.get("size"), 0.0)
        side = str(trade.get("side", "")).lower()

        if side == "buy":
            buy_volume += size
        elif side == "sell":
            sell_volume += size

    total = buy_volume + sell_volume
    if total <= 0:
        return None

    return buy_volume / total


def get_bitget_context():
    result = {
        "funding": None,
        "open_interest": None,
        "oi_change": None,
        "taker_ratio": None,
    }

    functions = [
        ("funding", get_bitget_funding),
        ("open_interest", get_bitget_open_interest),
        ("oi_change", get_bitget_oi_change),
        ("taker_ratio", get_bitget_taker_ratio),
    ]

    for key, function in functions:
        try:
            result[key] = function()
            log(f"Bitget {key}: received")
        except Exception as exc:
            log(f"Bitget {key} error: {exc}")

    return result


# =========================================================
# MARKET SENTIMENT CONTEXT
# =========================================================

def get_fear_greed():
    try:
        data = get_json("https://api.alternative.me/fng/", {"limit": 1})
        rows = data.get("data", [])
        if rows:
            return safe_float(rows[0].get("value"))
    except Exception as exc:
        log(f"Fear & Greed error: {exc}")

    return None


def get_coingecko_market_change():
    try:
        headers = {}
        if CG_KEY:
            headers["x-cg-demo-api-key"] = CG_KEY

        data = get_json(
            f"{COINGECKO_BASE}/global",
            headers=headers
        )

        market_data = data.get("data", {})
        return safe_float(
            market_data.get("market_cap_change_percentage_24h_usd")
        )

    except Exception as exc:
        log(f"CoinGecko error: {exc}")
        return None


# =========================================================
# SIGNAL SCORING
# =========================================================

def calculate_total_score(timeframes):
    total = 0.0

    for interval, settings in TIMEFRAMES.items():
        total += (
            timeframes[interval]["score"] *
            settings["weight"]
        )

    return round(total, 2)


def candidate_signal(score):
    if score >= LONG_THRESHOLD:
        return "LONG"

    if score <= SHORT_THRESHOLD:
        return "SHORT"

    return "WAIT"


# =========================================================
# GITHUB STATE PERSISTENCE
# =========================================================

def github_headers():
    if not GITHUB_TOKEN:
        raise RuntimeError("GITHUB_TOKEN is missing.")

    return {
        "Authorization": f"Bearer {GITHUB_TOKEN}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }


def state_url():
    if not GITHUB_REPOSITORY:
        raise RuntimeError("GITHUB_REPOSITORY is missing.")

    return (
        f"https://api.github.com/repos/{GITHUB_REPOSITORY}"
        f"/contents/{STATE_PATH}"
    )


def load_state():
    default = {
        "confirmed_signal": "WAIT",
        "pending_signal": "WAIT",
        "pending_count": 0,
        "last_candle": 0,
        "last_sent_signal": "",
        "last_sent_time": 0,
    }

    response = SESSION.get(
        state_url(),
        headers=github_headers(),
        params={"ref": GITHUB_REF_NAME},
        timeout=TIMEOUT,
    )

    if response.status_code == 404:
        log("State file not found. Starting with a new state.")
        return default

    if response.status_code != 200:
        raise RuntimeError(
            f"GitHub state read failed: "
            f"{response.status_code} {response.text[:300]}"
        )

    data = response.json()
    content = base64.b64decode(data["content"]).decode("utf-8")
    state = json.loads(content)

    for key, value in default.items():
        if key not in state:
            state[key] = value

    state["_sha"] = data.get("sha")
    return state


def save_state(state):
    clean_state = {
        key: value
        for key, value in state.items()
        if not key.startswith("_")
    }

    content = json.dumps(
        clean_state,
        ensure_ascii=False,
        indent=2
    )

    encoded = base64.b64encode(
        content.encode("utf-8")
    ).decode("utf-8")

    payload = {
        "message": "Update BTC signal state",
        "content": encoded,
        "branch": GITHUB_REF_NAME,
    }

    if state.get("_sha"):
        payload["sha"] = state["_sha"]

    response = SESSION.put(
        state_url(),
        headers=github_headers(),
        json=payload,
        timeout=TIMEOUT,
    )

    if response.status_code not in (200, 201):
        raise RuntimeError(
            f"GitHub state save failed: "
            f"{response.status_code} {response.text[:400]}"
        )

    log("GitHub state saved successfully.")


# =========================================================
# ANTI-FLIP CONFIRMATION
# =========================================================

def confirm_signal(state, candidate, candle_time):
    current = state.get("confirmed_signal", "WAIT")

    if candle_time <= int(state.get("last_candle", 0)):
        log("No new closed 5m candle. Confirmation not increased.")
        return current, False

    state["last_candle"] = candle_time

    if candidate == current:
        state["pending_signal"] = "WAIT"
        state["pending_count"] = 0
        return current, False

    if candidate == "WAIT":
        state["pending_signal"] = "WAIT"
        state["pending_count"] = 0
        return current, False

    if state.get("pending_signal") == candidate:
        state["pending_count"] = int(state.get("pending_count", 0)) + 1
    else:
        state["pending_signal"] = candidate
        state["pending_count"] = 1

    needed = INITIAL_CONFIRMATIONS

    if current in ("LONG", "SHORT") and candidate != current:
        needed = REVERSAL_CONFIRMATIONS

    log(
        f"Signal confirmation: {candidate} "
        f"{state['pending_count']}/{needed}"
    )

    if state["pending_count"] >= needed:
        state["confirmed_signal"] = candidate
        state["pending_signal"] = "WAIT"
        state["pending_count"] = 0
        return candidate, True

    return current, False


# =========================================================
# REPORT
# =========================================================

def make_report(
    price,
    total_score,
    candidate,
    final_signal,
    timeframes,
    bitget,
    fear_greed,
    market_change,
    state,
    changed
):
    signal_names = {
        "LONG": "🟢 خرید / LONG",
        "SHORT": "🔴 فروش / SHORT",
        "WAIT": "⚪ صبر کن / WAIT",
    }

    lines = [
        "🐋 BTC INTELLIGENCE 5M V3.1",
        "━━━━━━━━━━━━━━━━━━",
        f"🕒 {utc_now()}",
        f"💰 قیمت BTC: {fmt_price(price)} USDT",
        f"📊 امتیاز تحلیلی: {total_score:+.2f}",
        "",
        "📈 وضعیت تایم‌فریم‌ها:",
    ]

    for interval, settings in TIMEFRAMES.items():
        item = timeframes[interval]
        lines.append(
            f"{settings['label']}: {item['direction']} "
            f"| امتیاز {item['score']:+d}"
        )

    lines.extend([
        "",
        f"🔎 سیگنال خام: {signal_names[candidate]}",
        f"🎯 تصمیم تأییدشده: {signal_names[final_signal]}",
    ])

    if state.get("pending_signal") in ("LONG", "SHORT"):
        needed = INITIAL_CONFIRMATIONS
        if state.get("confirmed_signal") in ("LONG", "SHORT"):
            needed = REVERSAL_CONFIRMATIONS

        lines.append(
            f"⏳ تأیید سیگنال: {state['pending_count']}/{needed} "
            "کندل بسته‌شده"
        )

    lines.extend([
        "",
        "📚 اطلاعات Bitget Futures:",
        f"Funding: {fmt_percent(bitget['funding'], 5)}",
        (
            f"Open Interest: {bitget['open_interest']:,.4f} BTC"
            if bitget["open_interest"] is not None
            else "Open Interest: دریافت نشد"
        ),
        f"تغییر OI پنج دقیقه: {fmt_percent(bitget['oi_change'], 3)}",
        (
            f"نسبت خرید معاملات اخیر: {bitget['taker_ratio'] * 100:.1f}%"
            if bitget["taker_ratio"] is not None
            else "نسبت خرید معاملات اخیر: دریافت نشد"
        ),
        "توجه: نسبت معاملات Bitget از حداکثر ۱۰۰ معامله اخیر محاسبه شده است.",
        "",
        "🌐 اطلاعات بازار:",
        (
            f"Fear & Greed: {fear_greed:.0f}/100"
            if fear_greed is not None
            else "Fear & Greed: دریافت نشد"
        ),
        (
            f"تغییر ارزش بازار ۲۴ ساعت: {market_change:+.2f}%"
            if market_change is not None
            else "تغییر ارزش بازار ۲۴ ساعت: دریافت نشد"
        ),
        "",
        "🛡️ فیلتر ضد تغییر جهت سریع فعال است.",
        "⚠️ این خروجی تحلیل است، نه تضمین سود یا سفارش خودکار.",
    ])

    if changed:
        lines.append("🔔 وضعیت تأییدشده تغییر کرده است.")

    return "\n".join(lines)


# =========================================================
# MAIN
# =========================================================

def main():
    log("Starting BTC INTELLIGENCE 5M V3.1...")

    if not BOT_TOKEN or not CHAT_ID:
        raise RuntimeError(
            "Telegram secrets missing: "
            "check TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID."
        )

    price = get_binance_price()
    log(f"BTC price: {price}")

    timeframes = {}

    for interval in TIMEFRAMES:
        try:
            timeframes[interval] = analyze_timeframe(interval)
            log(
                f"{interval}: {timeframes[interval]['direction']} "
                f"score={timeframes[interval]['score']}"
            )
        except Exception as exc:
            raise RuntimeError(
                f"Cannot analyze {interval}: {exc}"
            )

    total_score = calculate_total_score(timeframes)
    candidate = candidate_signal(total_score)

    bitget = get_bitget_context()
    fear_greed = get_fear_greed()
    market_change = get_coingecko_market_change()

    state = load_state()
    previous_signal = state.get("confirmed_signal", "WAIT")

    # Use the newest closed 5m candle as the confirmation clock.
    candle_time = timeframes["5m"]["last_candle_time"]

    final_signal, changed = confirm_signal(
        state,
        candidate,
        candle_time
    )

    # Save state before Telegram delivery.
    save_state(state)

    now = int(time.time())
    last_sent_time = int(state.get("last_sent_time", 0))
    last_sent_signal = state.get("last_sent_signal", "")

    signal_changed_since_delivery = (
        final_signal != last_sent_signal
    )

    periodic_report_due = (
        now - last_sent_time >= REPORT_INTERVAL_SECONDS
    )

    should_send = (
        signal_changed_since_delivery or periodic_report_due
    )

    report = make_report(
        price,
        total_score,
        candidate,
        final_signal,
        timeframes,
        bitget,
        fear_greed,
        market_change,
        state,
        changed or (previous_signal != final_signal)
    )

    print("\n" + report + "\n", flush=True)

    if should_send:
        sent = telegram_send(report)

        if sent:
            state["last_sent_signal"] = final_signal
            state["last_sent_time"] = now
            save_state(state)
        else:
            raise RuntimeError(
                "Telegram message could not be delivered. "
                "See TELEGRAM ERROR lines above."
            )
    else:
        log("Telegram: No signal change; next periodic report is not due yet.")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        log(f"FATAL ERROR: {exc}")
        raise
