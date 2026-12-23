import os
import json
import time
import base64
import math
import requests
from datetime import datetime, timezone

# =========================================================
# BTC INTELLIGENCE V4
# 5m EMA 12/25 MASTER + HTF CONFIRMATION
# Binance Spot + Bitget Futures + Telegram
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

TIMEFRAMES = ["5m", "15m", "1h", "4h"]

EMA_FAST = 12
EMA_SLOW = 25

# Number of recent closed candles used to examine swing levels.
SWING_LOOKBACK = 50
SWING_LEFT = 3
SWING_RIGHT = 3

INITIAL_CONFIRMATIONS = 2
REVERSAL_CONFIRMATIONS = 3

REPORT_INTERVAL_SECONDS = 300
STATE_PATH = "signal_state.json"
TIMEOUT = 15

SESSION = requests.Session()
SESSION.headers.update({
    "User-Agent": "BTC-Intelligence-V4/1.0",
    "Accept": "application/json",
})


# =========================================================
# HELPERS
# =========================================================

def log(message):
    print(str(message), flush=True)


def safe_float(value, default=None):
    try:
        number = float(value)
        if math.isfinite(number):
            return number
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
    return "ناموجود" if value is None else f"{value:,.2f}"


def fmt_percent(value, digits=3):
    return "ناموجود" if value is None else f"{value * 100:+.{digits}f}%"


def utc_now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


# =========================================================
# TELEGRAM
# =========================================================

def telegram_send(message):
    if not BOT_TOKEN:
        raise RuntimeError("TELEGRAM_BOT_TOKEN is empty.")

    if not CHAT_ID:
        raise RuntimeError("TELEGRAM_CHAT_ID is empty.")

    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"

    payload = {
        "chat_id": CHAT_ID,
        "text": message,
        "disable_web_page_preview": True,
        "reply_markup": {
            "keyboard": [
                [{"text": "اجرای تحلیل 🚀"}]
            ],
            "resize_keyboard": True,
            "is_persistent": True,
            "input_field_placeholder": "برای دریافت تحلیل جدید بزن",
        },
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
                log("TELEGRAM: Message delivered.")
                return True

            log(
                f"TELEGRAM ERROR {attempt}: "
                f"HTTP {response.status_code} "
                f"{result.get('description', response.text[:300])}"
            )

        except requests.RequestException as exc:
            log(f"TELEGRAM NETWORK ERROR {attempt}: {exc}")

        if attempt < 3:
            time.sleep(attempt * 2)

    return False


# =========================================================
# BINANCE SPOT
# =========================================================

def get_binance_price():
    data = get_json(
        f"{BINANCE_BASE}/api/v3/ticker/price",
        {"symbol": SYMBOL}
    )

    price = safe_float(data.get("price"))

    if price is None:
        raise RuntimeError("Invalid Binance BTC price.")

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

    if not isinstance(data, list) or len(data) < 60:
        raise RuntimeError(f"Insufficient candles for {interval}")

    # Exclude the currently forming candle.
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
# EMA / RSI / ATR
# =========================================================

def ema(values, period):
    if len(values) < period:
        return None

    multiplier = 2.0 / (period + 1.0)
    current = sum(values[:period]) / period

    for value in values[period:]:
        current = (
            value * multiplier
            + current * (1.0 - multiplier)
        )

    return current


def ema_series(values, period):
    if len(values) < period:
        return []

    multiplier = 2.0 / (period + 1.0)
    current = sum(values[:period]) / period

    result = [None] * (period - 1)
    result.append(current)

    for value in values[period:]:
        current = (
            value * multiplier
            + current * (1.0 - multiplier)
        )
        result.append(current)

    return result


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
        avg_gain = (
            avg_gain * (period - 1) + gains[i]
        ) / period

        avg_loss = (
            avg_loss * (period - 1) + losses[i]
        ) / period

    if avg_loss == 0:
        return 100.0

    rs = avg_gain / avg_loss
    return 100.0 - (100.0 / (1.0 + rs))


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


# =========================================================
# SWING HIGH / LOW
# =========================================================

def find_swing_levels(candles):
    sample = candles[-SWING_LOOKBACK:]

    swing_highs = []
    swing_lows = []

    start = SWING_LEFT
    end = len(sample) - SWING_RIGHT

    for i in range(start, end):
        high = sample[i]["high"]
        low = sample[i]["low"]

        left = sample[i - SWING_LEFT:i]
        right = sample[i + 1:i + 1 + SWING_RIGHT]

        is_swing_high = (
            all(high > item["high"] for item in left)
            and all(high >= item["high"] for item in right)
        )

        is_swing_low = (
            all(low < item["low"] for item in left)
            and all(low <= item["low"] for item in right)
        )

        if is_swing_high:
            swing_highs.append({
                "price": high,
                "time": sample[i]["time"],
            })

        if is_swing_low:
            swing_lows.append({
                "price": low,
                "time": sample[i]["time"],
            })

    latest_high = swing_highs[-1] if swing_highs else None
    latest_low = swing_lows[-1] if swing_lows else None

    return latest_high, latest_low


# =========================================================
# TIMEFRAME TREND ANALYSIS
# =========================================================

def analyze_timeframe(interval):
    candles = get_candles(interval)
    closes = [c["close"] for c in candles]

    fast_line = ema_series(closes, EMA_FAST)
    slow_line = ema_series(closes, EMA_SLOW)

    if not fast_line or not slow_line:
        raise RuntimeError(f"EMA calculation failed: {interval}")

    fast_now = fast_line[-1]
    slow_now = slow_line[-1]

    fast_prev = fast_line[-2]
    slow_prev = slow_line[-2]

    last = candles[-1]
    previous = candles[-2]

    close = last["close"]

    # Direction is based on the EMA relationship and price position.
    if fast_now > slow_now and close > fast_now:
        direction = "LONG"
        trend_text = "صعودی"
    elif fast_now < slow_now and close < fast_now:
        direction = "SHORT"
        trend_text = "نزولی"
    else:
        direction = "WAIT"
        trend_text = "خنثی / نامشخص"

    # Detect a crossover on the latest CLOSED candle.
    cross = "NONE"

    if fast_prev <= slow_prev and fast_now > slow_now:
        cross = "BULLISH"
    elif fast_prev >= slow_prev and fast_now < slow_now:
        cross = "BEARISH"

    latest_high, latest_low = find_swing_levels(candles)

    breakout = "NONE"

    if latest_high and close > latest_high["price"]:
        breakout = "UP"
    elif latest_low and close < latest_low["price"]:
        breakout = "DOWN"

    rsi_value = rsi(closes)
    atr_value = atr(candles)

    volume_values = [c["volume"] for c in candles[-21:-1]]
    average_volume = (
        sum(volume_values) / len(volume_values)
        if volume_values else 0
    )

    volume_ratio = (
        last["volume"] / average_volume
        if average_volume > 0 else None
    )

    taker_ratio = (
        last["taker_buy_volume"] / last["volume"]
        if last["volume"] > 0 else None
    )

    return {
        "direction": direction,
        "trend_text": trend_text,
        "fast_ema": fast_now,
        "slow_ema": slow_now,
        "cross": cross,
        "breakout": breakout,
        "swing_high": latest_high["price"] if latest_high else None,
        "swing_low": latest_low["price"] if latest_low else None,
        "rsi": rsi_value,
        "atr": atr_value,
        "volume_ratio": volume_ratio,
        "taker_ratio": taker_ratio,
        "close": close,
        "last_candle_time": last["time"],
        "previous_candle_time": previous["time"],
    }


# =========================================================
# BITGET FUTURES DATA
# =========================================================

def bitget_request(path, params):
    data = get_json(
        f"{BITGET_BASE}{path}",
        params
    )

    if not isinstance(data, dict) or data.get("code") != "00000":
        raise RuntimeError(f"Bitget API error: {str(data)[:300]}")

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
        key=lambda item: int(item.get("timestamp", 0))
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

    providers = [
        ("funding", get_bitget_funding),
        ("open_interest", get_bitget_open_interest),
        ("oi_change", get_bitget_oi_change),
        ("taker_ratio", get_bitget_taker_ratio),
    ]

    for key, function in providers:
        try:
            result[key] = function()
            log(f"Bitget {key}: received")
        except Exception as exc:
            log(f"Bitget {key} error: {exc}")

    return result


# =========================================================
# MARKET SENTIMENT
# =========================================================

def get_fear_greed():
    try:
        data = get_json(
            "https://api.alternative.me/fng/",
            {"limit": 1}
        )

        rows = data.get("data", [])

        if rows:
            return safe_float(rows[0].get("value"))

    except Exception as exc:
        log(f"Fear & Greed error: {exc}")

    return None


def get_market_change():
    try:
        headers = {}

        if CG_KEY:
            headers["x-cg-demo-api-key"] = CG_KEY

        data = get_json(
            f"{COINGECKO_BASE}/global",
            headers=headers
        )

        return safe_float(
            data.get("data", {}).get(
                "market_cap_change_percentage_24h_usd"
            )
        )

    except Exception as exc:
        log(f"CoinGecko error: {exc}")

    return None


# =========================================================
# MASTER SIGNAL: 5m + HTF CONFIRMATION
# =========================================================

def build_candidate(timeframes):
    master = timeframes["5m"]

    if master["direction"] not in ("LONG", "SHORT"):
        return "WAIT", "روند ۵ دقیقه هنوز مشخص نیست", 0

    direction = master["direction"]

    higher = ["15m", "1h", "4h"]

    aligned = sum(
        1 for tf in higher
        if timeframes[tf]["direction"] == direction
    )

    opposite = sum(
        1 for tf in higher
        if timeframes[tf]["direction"] in ("LONG", "SHORT")
        and timeframes[tf]["direction"] != direction
    )

    # Two higher timeframes must confirm the 5m direction.
    if aligned < 2:
        return (
            "WAIT",
            f"تأیید تایم‌فریم‌های بالاتر کافی نیست ({aligned}/3)",
            aligned
        )

    # A strong opposite 4h trend is not an automatic veto,
    # but is reported as a risk in the final message.
    reasons = []

    if master["cross"] == "BULLISH" and direction == "LONG":
        reasons.append("تقاطع صعودی EMA در ۵ دقیقه")

    elif master["cross"] == "BEARISH" and direction == "SHORT":
        reasons.append("تقاطع نزولی EMA در ۵ دقیقه")

    if master["breakout"] == "UP" and direction == "LONG":
        reasons.append("شکست سقف نوسانی")

    elif master["breakout"] == "DOWN" and direction == "SHORT":
        reasons.append("شکست کف نوسانی")

    if aligned >= 2:
        reasons.append(f"تأیید {aligned} تایم‌فریم بالاتر")

    if opposite:
        reasons.append(f"هشدار: {opposite} تایم‌فریم مخالف")

    if not reasons:
        reasons.append("هم‌جهتی EMA و تایم‌فریم‌های تأییدکننده")

    return direction, "؛ ".join(reasons), aligned


# =========================================================
# GITHUB STATE
# =========================================================

def telegram_manual_request(state):
    """Check for an owner-sent /analyze command in Telegram."""
    offset = int(state.get("telegram_update_offset", 0))
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/getUpdates"
    try:
        response = SESSION.get(
            url,
            params={"offset": offset, "limit": 100, "timeout": 0},
            timeout=10
        )
        response.raise_for_status()
        payload = response.json()
        if not payload.get("ok"):
            log("Telegram getUpdates returned not-ok.")
            return False

        requested = False
        for update in payload.get("result", []):
            state["telegram_update_offset"] = max(
                int(state.get("telegram_update_offset", 0)),
                int(update.get("update_id", 0)) + 1
            )
            message = update.get("message") or update.get("edited_message") or {}
            chat = message.get("chat") or {}
            words = (message.get("text") or "").strip().split()
            command = words[0].split("@")[0].lower() if words else ""
            button_pressed = (message.get("text") or "").strip()
            if str(chat.get("id", "")) == str(CHAT_ID) and (
                command in ("/analyze", "/analysis")
                or button_pressed == "اجرای تحلیل 🚀"
            ):
                requested = True

        if requested:
            log("Telegram manual analysis requested.")
        return requested
    except requests.RequestException as exc:
        log(f"Telegram command check failed: {exc}")
        return False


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
        "previous_direction": "WAIT",
        "pending_signal": "WAIT",
        "pending_count": 0,
        "last_candle": 0,
        "last_sent_signal": "",
        "last_sent_time": 0,
        "telegram_update_offset": 0,
    }

    response = SESSION.get(
        state_url(),
        headers=github_headers(),
        params={"ref": GITHUB_REF_NAME},
        timeout=TIMEOUT
    )

    if response.status_code == 404:
        log("State file not found. New state will be created.")
        return default

    if response.status_code != 200:
        raise RuntimeError(
            f"GitHub state read failed: "
            f"{response.status_code} {response.text[:300]}"
        )

    result = response.json()

    decoded = base64.b64decode(
        result["content"]
    ).decode("utf-8")

    state = json.loads(decoded)

    for key, value in default.items():
        if key not in state:
            state[key] = value

    state["_sha"] = result.get("sha")

    return state


def save_state(state):
    clean = {
        key: value
        for key, value in state.items()
        if not key.startswith("_")
    }

    encoded = base64.b64encode(
        json.dumps(
            clean,
            ensure_ascii=False,
            indent=2
        ).encode("utf-8")
    ).decode("utf-8")

    payload = {
        "message": "Update BTC V4 signal state",
        "content": encoded,
        "branch": GITHUB_REF_NAME,
    }

    if state.get("_sha"):
        payload["sha"] = state["_sha"]

    response = SESSION.put(
        state_url(),
        headers=github_headers(),
        json=payload,
        timeout=TIMEOUT
    )

    if response.status_code not in (200, 201):
        raise RuntimeError(
            f"GitHub state save failed: "
            f"{response.status_code} {response.text[:400]}"
        )

    result = response.json()
    state["_sha"] = result["content"]["sha"]

    log("GitHub state saved.")


# =========================================================
# ANTI-FLIP CONFIRMATION
# =========================================================

def confirm_signal(state, candidate, candle_time):
    current = state.get("confirmed_signal", "WAIT")
    previous_direction = state.get("previous_direction", current)

    # Count each closed 5m candle only once.
    if candle_time <= int(state.get("last_candle", 0)):
        log("No new closed 5m candle.")
        if candidate == current:
            return current, False
        return "WAIT", False

    state["last_candle"] = candle_time

    # If conditions become unclear, immediately stop showing an old
    # buy/sell instruction. Keep the last direction only for reversal
    # confirmation, not as the active decision.
    if candidate == "WAIT":
        if current in ("LONG", "SHORT"):
            state["previous_direction"] = current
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

    required = INITIAL_CONFIRMATIONS
    if previous_direction in ("LONG", "SHORT") and candidate != previous_direction:
        required = REVERSAL_CONFIRMATIONS

    log(f"Confirmation {candidate}: {state['pending_count']}/{required}")

    if state["pending_count"] >= required:
        state["confirmed_signal"] = candidate
        state["previous_direction"] = candidate
        state["pending_signal"] = "WAIT"
        state["pending_count"] = 0
        return candidate, True

    return "WAIT", False

# =========================================================
# REPORT
# =========================================================

def signal_label(signal):
    if signal == "LONG":
        return "🟢 خرید (لانگ)"
    if signal == "SHORT":
        return "🔴 فروش (شرت)"
    return "⚪ صبر کن"


def make_report(
    price,
    timeframes,
    bitget,
    fear_greed,
    market_change,
    candidate,
    reason,
    aligned,
    final_signal,
    state,
    changed
):
    master = timeframes["5m"]

    labels = {
        "5m": "۵ دقیقه",
        "15m": "۱۵ دقیقه",
        "1h": "۱ ساعت",
        "4h": "۴ ساعت",
    }

    lines = [
        "🐋 تحلیل هوشمند بیت‌کوین",
        "━━━━━━━━━━━━━━━━━━",
        f"🕒 {utc_now()}",
        f"💰 قیمت: {fmt_price(price)} تتر",
        "",
        f"🎯 تصمیم: {signal_label(final_signal)}",
        f"📌 وضعیت خام بازار: {signal_label(candidate)}",
        f"🔎 دلیل اصلی: {reason}",
        "",
        "📊 جهت روند:",
    ]

    for interval in TIMEFRAMES:
        item = timeframes[interval]
        lines.append(
            f"{labels[interval]}: {item['trend_text']} "
            f"(EMA12 {item['fast_ema']:.2f} / EMA25 {item['slow_ema']:.2f})"
        )

    lines.extend([
        "",
        "📍 داده‌های مهم ۵ دقیقه:",
        f"RSI: {master['rsi']:.1f}" if master["rsi"] is not None else "RSI: ناموجود",
        f"شکست سطح: {'صعودی' if master['breakout'] == 'UP' else 'نزولی' if master['breakout'] == 'DOWN' else 'ندارد'}",
        f"سقف نوسانی: {fmt_price(master['swing_high'])}",
        f"کف نوسانی: {fmt_price(master['swing_low'])}",
        "",
        "🐋 جریان معاملات فیوچرز:",
        f"نرخ تأمین مالی: {fmt_percent(bitget['funding'], 5)}",
        f"تغییر موقعیت‌های باز: {fmt_percent(bitget['oi_change'])}",
        (
            f"نسبت خرید معاملات اخیر: {bitget['taker_ratio'] * 100:.1f}%"
            if bitget["taker_ratio"] is not None
            else "نسبت خرید معاملات اخیر: ناموجود"
        ),
    ])

    # Keep the three market-context items in a separate footer,
    # visually apart from the main BTC analysis.
    footer = [
        "",
        "━━━━━━━━━━━━━━━━━━",
        "📌 اطلاعات تکمیلی بازار",
        (
            f"ترس و طمع: {fear_greed:.0f} از ۱۰۰"
            if fear_greed is not None
            else "ترس و طمع: ناموجود"
        ),
        (
            f"تغییر ارزش کل بازار در ۲۴ ساعت: {market_change:+.2f}%"
            if market_change is not None
            else "تغییر ارزش کل بازار: ناموجود"
        ),
    ]

    if state.get("pending_signal") in ("LONG", "SHORT"):
        required = REVERSAL_CONFIRMATIONS if state.get("confirmed_signal") in ("LONG", "SHORT") else INITIAL_CONFIRMATIONS
        footer.append(
            f"وضعیت تأیید: {state['pending_count']} از {required} کندل بسته‌شده"
        )
    elif final_signal in ("LONG", "SHORT"):
        footer.append("وضعیت تأیید: سیگنال تأیید شده")
    else:
        footer.append("وضعیت تأیید: هنوز سیگنال ورود تأیید نشده")

    if changed:
        footer.append("🔔 تصمیم نهایی تغییر کرد.")

    lines.extend(footer)

    lines.extend([
        "",
        "🛡️ تغییر جهت فقط پس از تأیید چند کندل انجام می‌شود.",
        "⚠️ این تحلیل سیگنال کمکی است؛ تضمین سود یا اجرای خودکار معامله نیست.",
    ])

    return "\n".join(lines)

# =========================================================
# MAIN
# =========================================================

def main():
    log("Starting BTC INTELLIGENCE V4...")

    if not BOT_TOKEN or not CHAT_ID:
        raise RuntimeError(
            "Telegram secrets missing. Check bot token and chat ID."
        )

    price = get_binance_price()
    log(f"BTC price: {price}")

    timeframes = {}

    for interval in TIMEFRAMES:
        timeframes[interval] = analyze_timeframe(interval)

        log(
            f"{interval}: "
            f"{timeframes[interval]['direction']} "
            f"EMA12={timeframes[interval]['fast_ema']:.2f} "
            f"EMA25={timeframes[interval]['slow_ema']:.2f}"
        )

    candidate, reason, aligned = build_candidate(timeframes)

    bitget = get_bitget_context()
    fear_greed = get_fear_greed()
    market_change = get_market_change()

    state = load_state()
    manual_requested = telegram_manual_request(state)
    previous_signal = state.get("confirmed_signal", "WAIT")

    candle_time = timeframes["5m"]["last_candle_time"]

    final_signal, changed = confirm_signal(
        state,
        candidate,
        candle_time
    )

    # Save the anti-flip state before attempting delivery.
    save_state(state)

    now = int(time.time())

    periodic_due = (
        now - int(state.get("last_sent_time", 0))
        >= REPORT_INTERVAL_SECONDS
    )

    signal_needs_delivery = (
        final_signal != state.get("last_sent_signal", "")
    )

    should_send = manual_requested or signal_needs_delivery or periodic_due

    report = make_report(
        price,
        timeframes,
        bitget,
        fear_greed,
        market_change,
        candidate,
        reason,
        aligned,
        final_signal,
        state,
        changed or previous_signal != final_signal
    )

    print("\n" + report + "\n", flush=True)

    if should_send:
        if not telegram_send(report):
            raise RuntimeError(
                "Telegram delivery failed after 3 attempts."
            )

        state["last_sent_signal"] = final_signal
        state["last_sent_time"] = now

        save_state(state)

    else:
        save_state(state)
        log("Telegram: No change and periodic report is not due.")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        log(f"FATAL ERROR: {exc}")
        raise
