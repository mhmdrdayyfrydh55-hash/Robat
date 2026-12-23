import os
import json
import time
import base64
import requests
from datetime import datetime, timezone

# =========================================================
# BTC INTELLIGENCE 5M - LONG / SHORT / WAIT
# =========================================================

BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")
CG_KEY = os.getenv("COINGECKO_DEMO_API_KEY", "")

GITHUB_TOKEN = os.getenv("GITHUB_TOKEN", "")
GITHUB_REPOSITORY = os.getenv("GITHUB_REPOSITORY", "")
GITHUB_BRANCH = os.getenv("GITHUB_REF_NAME", "main")
STATE_FILE = "signal_state.json"

BINANCE = "https://data-api.binance.vision"
FUTURES = "https://fapi.binance.com"
COINGECKO = "https://api.coingecko.com/api/v3"

SYMBOL = "BTCUSDT"
TIMEFRAMES = ["5m", "15m", "1h", "4h"]

# Signal controls
LONG_THRESHOLD = 5
SHORT_THRESHOLD = -5
NORMAL_CONFIRMATION = 2
REVERSAL_CONFIRMATION = 3

# Only send repeated status after this many minutes
REPORT_INTERVAL = 30

SESSION = requests.Session()
SESSION.headers.update({"User-Agent": "BTC-Intelligence-5M/3.0"})


# =========================================================
# GENERAL
# =========================================================

def now_text():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def safe_float(value, default=None):
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def api_get(url, params=None, headers=None, timeout=12):
    try:
        response = SESSION.get(
            url,
            params=params,
            headers=headers,
            timeout=timeout
        )
        response.raise_for_status()
        return response.json(), None
    except Exception as exc:
        return None, str(exc)[:180]


def telegram_send(message):
    if not BOT_TOKEN or not CHAT_ID:
        print("Telegram credentials are missing.")
        return False

    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"

    try:
        response = SESSION.post(
            url,
            json={
                "chat_id": CHAT_ID,
                "text": message,
                "disable_web_page_preview": True
            },
            timeout=15
        )
        response.raise_for_status()
        return True
    except Exception as exc:
        print("Telegram error:", str(exc))
        return False


# =========================================================
# GITHUB STATE
# =========================================================

def github_headers():
    return {
        "Authorization": f"Bearer {GITHUB_TOKEN}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28"
    }


def load_state():
    default = {
        "last_candle": 0,
        "candidate": "WAIT",
        "candidate_count": 0,
        "active_signal": "WAIT",
        "last_report_time": 0,
        "last_report_signal": "",
        "last_reason": ""
    }

    if not GITHUB_TOKEN or not GITHUB_REPOSITORY:
        print("GitHub state storage unavailable; using temporary state.")
        return default

    url = (
        f"https://api.github.com/repos/{GITHUB_REPOSITORY}"
        f"/contents/{STATE_FILE}"
    )

    data, error = api_get(
        url,
        headers=github_headers(),
        timeout=15
    )

    if error or not isinstance(data, dict):
        return default

    try:
        raw = base64.b64decode(data["content"]).decode("utf-8")
        state = json.loads(raw)
        default.update(state)
        return default
    except Exception as exc:
        print("State read error:", str(exc))
        return default


def save_state(state):
    if not GITHUB_TOKEN or not GITHUB_REPOSITORY:
        print("State not saved: GitHub credentials unavailable.")
        return False

    url = (
        f"https://api.github.com/repos/{GITHUB_REPOSITORY}"
        f"/contents/{STATE_FILE}"
    )

    # Read the latest SHA immediately before writing.
    existing, _ = api_get(
        url,
        headers=github_headers(),
        timeout=15
    )

    payload = {
        "message": "Update BTC signal state",
        "content": base64.b64encode(
            json.dumps(state, ensure_ascii=False).encode("utf-8")
        ).decode("ascii"),
        "branch": GITHUB_BRANCH
    }

    if isinstance(existing, dict) and existing.get("sha"):
        payload["sha"] = existing["sha"]

    try:
        response = SESSION.put(
            url,
            headers=github_headers(),
            json=payload,
            timeout=20
        )
        response.raise_for_status()
        return True
    except Exception as exc:
        print("State save error:", str(exc))
        return False


# =========================================================
# MARKET DATA
# =========================================================

def get_candles(interval, limit=230):
    url = f"{BINANCE}/api/v3/klines"

    data, error = api_get(
        url,
        params={
            "symbol": SYMBOL,
            "interval": interval,
            "limit": limit
        }
    )

    if error or not isinstance(data, list):
        print(f"Binance candles {interval} error:", error)
        return None

    # Remove the currently open candle.
    now_ms = int(time.time() * 1000)
    closed = [c for c in data if int(c[6]) < now_ms]

    if len(closed) < 205:
        print(f"Not enough closed candles for {interval}.")
        return None

    return {
        "time": int(closed[-1][0]),
        "open": [float(c[1]) for c in closed],
        "high": [float(c[2]) for c in closed],
        "low": [float(c[3]) for c in closed],
        "close": [float(c[4]) for c in closed],
        "volume": [float(c[5]) for c in closed],
        "taker_buy": [float(c[9]) for c in closed]
    }


def get_futures_context():
    result = {
        "funding": None,
        "open_interest": None,
        "taker_ratio": None,
        "errors": []
    }

    endpoints = [
        (
            "funding",
            f"{FUTURES}/fapi/v1/fundingRate",
            {"symbol": SYMBOL, "limit": 1}
        ),
        (
            "open_interest",
            f"{FUTURES}/fapi/v1/openInterest",
            {"symbol": SYMBOL}
        ),
        (
            "taker_ratio",
            f"{FUTURES}/futures/data/takerlongshortRatio",
            {"symbol": SYMBOL, "period": "5m", "limit": 2}
        )
    ]

    for name, url, params in endpoints:
        data, error = api_get(url, params=params)

        if error:
            result["errors"].append(f"{name}: {error}")
            continue

        try:
            if name == "funding" and isinstance(data, list) and data:
                result["funding"] = safe_float(data[-1].get("fundingRate"))

            elif name == "open_interest" and isinstance(data, dict):
                result["open_interest"] = safe_float(data.get("openInterest"))

            elif name == "taker_ratio" and isinstance(data, list) and data:
                result["taker_ratio"] = safe_float(
                    data[-1].get("buySellRatio")
                )
        except Exception as exc:
            result["errors"].append(f"{name}: {str(exc)[:100]}")

    return result


def get_background_context():
    result = {
        "fear_greed": None,
        "market_cap_change": None,
        "errors": []
    }

    # Fear & Greed is daily background information, not a 5m trigger.
    data, error = api_get(
        "https://api.alternative.me/fng/",
        params={"limit": 1}
    )

    if error:
        result["errors"].append("Fear & Greed unavailable")
    else:
        try:
            result["fear_greed"] = int(data["data"][0]["value"])
        except Exception:
            result["errors"].append("Fear & Greed response invalid")

    headers = {}
    if CG_KEY:
        headers["x-cg-demo-api-key"] = CG_KEY

    data, error = api_get(
        f"{COINGECKO}/global",
        headers=headers
    )

    if error:
        result["errors"].append("CoinGecko unavailable")
    else:
        try:
            result["market_cap_change"] = safe_float(
                data["data"]["market_cap_change_percentage_24h_usd"]
            )
        except Exception:
            result["errors"].append("CoinGecko response invalid")

    return result


# =========================================================
# INDICATORS
# =========================================================

def ema(values, period):
    if len(values) < period:
        return None

    multiplier = 2 / (period + 1)
    current = sum(values[:period]) / period

    for value in values[period:]:
        current = (value * multiplier) + (
            current * (1 - multiplier)
        )

    return current


def rsi(values, period=14):
    if len(values) < period + 1:
        return None

    changes = [
        values[i] - values[i - 1]
        for i in range(1, len(values))
    ]

    gains = [max(x, 0) for x in changes]
    losses = [abs(min(x, 0)) for x in changes]

    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period

    for i in range(period, len(changes)):
        avg_gain = (
            (avg_gain * (period - 1)) + gains[i]
        ) / period
        avg_loss = (
            (avg_loss * (period - 1)) + losses[i]
        ) / period

    if avg_loss == 0:
        return 100.0

    rs = avg_gain / avg_loss
    return 100 - (100 / (1 + rs))


def atr(candles, period=14):
    high = candles["high"]
    low = candles["low"]
    close = candles["close"]

    trs = []

    for i in range(1, len(close)):
        trs.append(max(
            high[i] - low[i],
            abs(high[i] - close[i - 1]),
            abs(low[i] - close[i - 1])
        ))

    if len(trs) < period:
        return None

    value = sum(trs[:period]) / period

    for item in trs[period:]:
        value = ((value * (period - 1)) + item) / period

    return value


def analyze_timeframe(candles):
    close = candles["close"]
    volume = candles["volume"]
    taker_buy = candles["taker_buy"]

    price = close[-1]
    ema20 = ema(close, 20)
    ema50 = ema(close, 50)
    ema200 = ema(close, 200)
    rsi_value = rsi(close)
    atr_value = atr(candles)

    if None in (ema20, ema50, ema200, rsi_value, atr_value):
        return None

    score = 0
    reasons = []

    if price > ema20:
        score += 1
        reasons.append("قیمت بالای EMA20")
    else:
        score -= 1
        reasons.append("قیمت زیر EMA20")

    if ema20 > ema50:
        score += 1
        reasons.append("EMA20 بالای EMA50")
    else:
        score -= 1
        reasons.append("EMA20 زیر EMA50")

    if price > ema200:
        score += 1
        reasons.append("قیمت بالای EMA200")
    else:
        score -= 1
        reasons.append("قیمت زیر EMA200")

    if 52 <= rsi_value <= 68:
        score += 1
        reasons.append("RSI به نفع خریداران")
    elif 32 <= rsi_value <= 48:
        score -= 1
        reasons.append("RSI به نفع فروشندگان")
    elif rsi_value > 75:
        score -= 1
        reasons.append("RSI بیش از حد بالا")
    elif rsi_value < 25:
        score += 1
        reasons.append("RSI بیش از حد پایین")

    fast_macd = ema(close, 12)
    slow_macd = ema(close, 26)
    signal_line = None

    if fast_macd is not None and slow_macd is not None:
        # MACD direction from the latest and previous candle.
        previous_fast = ema(close[:-1], 12)
        previous_slow = ema(close[:-1], 26)

        if previous_fast is not None and previous_slow is not None:
            current_macd = fast_macd - slow_macd
            previous_macd = previous_fast - previous_slow

            if current_macd > previous_macd:
                score += 1
                reasons.append("شتاب MACD رو به بالا")
            elif current_macd < previous_macd:
                score -= 1
                reasons.append("شتاب MACD رو به پایین")

    avg_volume = sum(volume[-21:-1]) / 20
    volume_ratio = volume[-1] / avg_volume if avg_volume > 0 else 0

    # Taker buy pressure is calculated from Binance spot candle data.
    total_volume = volume[-1]
    buy_ratio = (
        taker_buy[-1] / total_volume
        if total_volume > 0 else 0.5
    )

    if volume_ratio >= 1.15:
        if buy_ratio >= 0.56:
            score += 1
            reasons.append("حجم بالا با فشار خرید")
        elif buy_ratio <= 0.44:
            score -= 1
            reasons.append("حجم بالا با فشار فروش")

    return {
        "price": price,
        "ema20": ema20,
        "ema50": ema50,
        "ema200": ema200,
        "rsi": rsi_value,
        "atr": atr_value,
        "volume_ratio": volume_ratio,
        "buy_ratio": buy_ratio,
        "score": score,
        "reasons": reasons,
        "candle_time": candles["time"],
        "high": candles["high"][-1],
        "low": candles["low"][-1]
    }


# =========================================================
# DECISION ENGINE
# =========================================================

def decide(analyses, futures, background):
    five = analyses["5m"]
    fifteen = analyses["15m"]
    one_hour = analyses["1h"]
    four_hour = analyses["4h"]

    # Higher timeframe direction is a filter, not an entry trigger.
    higher = one_hour["score"] + four_hour["score"]

    score = (
        five["score"] * 2
        + fifteen["score"]
        + one_hour["score"]
        + four_hour["score"]
    )

    reasons = []

    if five["score"] >= 2:
        reasons.append("ساختار ۵ دقیقه‌ای صعودی است")
    elif five["score"] <= -2:
        reasons.append("ساختار ۵ دقیقه‌ای نزولی است")
    else:
        reasons.append("ساختار ۵ دقیقه‌ای جهت واضحی ندارد")

    if fifteen["score"] > 0:
        reasons.append("تایم‌فریم ۱۵ دقیقه به نفع خریداران است")
    elif fifteen["score"] < 0:
        reasons.append("تایم‌فریم ۱۵ دقیقه به نفع فروشندگان است")

    if higher >= 2:
        reasons.append("روند ۱ و ۴ ساعته صعودی است")
    elif higher <= -2:
        reasons.append("روند ۱ و ۴ ساعته نزولی است")
    else:
        reasons.append("روند تایم‌فریم‌های بالاتر هم‌جهت نیست")

    # Optional futures context. Missing values are NOT treated as zero.
    if futures["funding"] is not None:
        if futures["funding"] > 0.0005:
            reasons.append("Funding مثبت و نسبتاً بالا؛ احتمال شلوغی لانگ")
        elif futures["funding"] < -0.0005:
            reasons.append("Funding منفی؛ احتمال شلوغی شرت")

    if futures["taker_ratio"] is not None:
        if futures["taker_ratio"] > 1.15:
            reasons.append("داده فیوچرز فشار خرید را نشان می‌دهد")
        elif futures["taker_ratio"] < 0.87:
            reasons.append("داده فیوچرز فشار فروش را نشان می‌دهد")

    fg = background["fear_greed"]
    if fg is not None:
        if fg <= 20:
            reasons.append("احساسات بازار در محدوده ترس شدید است")
        elif fg >= 80:
            reasons.append("احساسات بازار در محدوده طمع شدید است")

    # Strict alignment: no trade when short-term and higher trends disagree.
    if (
        five["score"] >= 2
        and fifteen["score"] > 0
        and higher >= 2
        and score >= LONG_THRESHOLD
    ):
        candidate = "LONG"

    elif (
        five["score"] <= -2
        and fifteen["score"] < 0
        and higher <= -2
        and score <= SHORT_THRESHOLD
    ):
        candidate = "SHORT"

    else:
        candidate = "WAIT"

    return candidate, score, reasons


# =========================================================
# SIGNAL CONFIRMATION
# =========================================================

def confirm_signal(candidate, state, candle_time):
    if candle_time == state.get("last_candle"):
        return "WAIT", False, "این کندل قبلاً بررسی شده است."

    state["last_candle"] = candle_time

    current = state.get("active_signal", "WAIT")
    previous_candidate = state.get("candidate", "WAIT")
    previous_count = int(state.get("candidate_count", 0))

    if candidate == "WAIT":
        state["candidate"] = "WAIT"
        state["candidate_count"] = 0
        return "WAIT", True, "شرایط ورود کامل نیست."

    if candidate == previous_candidate:
        count = previous_count + 1
    else:
        count = 1

    state["candidate"] = candidate
    state["candidate_count"] = count

    required = NORMAL_CONFIRMATION

    # Reversals need stronger confirmation than a fresh entry.
    if current in ("LONG", "SHORT") and candidate != current:
        required = REVERSAL_CONFIRMATION

    if count < required:
        return (
            "WAIT",
            True,
            f"جهت {candidate} دیده شده اما هنوز تأیید نشده "
            f"({count}/{required})."
        )

    state["active_signal"] = candidate
    state["candidate_count"] = 0
    state["candidate"] = "WAIT"

    return candidate, True, f"سیگنال {candidate} با {required} کندل تأیید شد."


# =========================================================
# REPORT
# =========================================================

def format_price(value):
    return f"{value:,.2f}"


def build_report(
    signal,
    score,
    reasons,
    analyses,
    futures,
    background,
    confirmation_reason
):
    five = analyses["5m"]
    price = five["price"]
    atr_value = five["atr"]

    if signal == "LONG":
        title = "🟢 بخر — LONG"
        stop = price - (1.5 * atr_value)
        target1 = price + (1.5 * atr_value)
        target2 = price + (2.5 * atr_value)

    elif signal == "SHORT":
        title = "🔴 بفروش — SHORT"
        stop = price + (1.5 * atr_value)
        target1 = price - (1.5 * atr_value)
        target2 = price - (2.5 * atr_value)

    else:
        title = "⚪ وایسا صبر کن — WAIT"
        stop = target1 = target2 = None

    lines = [
        "🐋 BTC INTELLIGENCE 5M",
        "━━━━━━━━━━━━━━━━━━",
        f"تصمیم نهایی: {title}",
        f"قیمت BTC: {format_price(price)} USDT",
        f"امتیاز تحلیلی: {score:+d}",
        "",
        "📊 وضعیت تایم‌فریم‌ها:"
    ]

    for tf in TIMEFRAMES:
        item = analyses[tf]
        if item["score"] > 0:
            direction = "صعودی"
        elif item["score"] < 0:
            direction = "نزولی"
        else:
            direction = "خنثی"

        lines.append(
            f"{tf}: {direction} | امتیاز {item['score']:+d}"
        )

    lines += [
        "",
        "🧠 دلیل تصمیم:"
    ]

    for reason in reasons[:7]:
        lines.append("• " + reason)

    lines.append("• " + confirmation_reason)

    lines += [
        "",
        f"RSI 5m: {five['rsi']:.1f}",
        f"حجم نسبت به میانگین: {five['volume_ratio']:.2f}x",
        f"فشار خرید کندل: {five['buy_ratio'] * 100:.1f}%",
        f"ATR 5m: {atr_value:.2f}"
    ]

    if stop is not None:
        lines += [
            "",
            "📍 محدوده‌های محاسباتی (تخمینی):",
            f"حد ضرر: {format_price(stop)}",
            f"هدف اول: {format_price(target1)}",
            f"هدف دوم: {format_price(target2)}"
        ]

    lines += [
        "",
        "🌐 داده‌های تکمیلی:"
    ]

    if futures["funding"] is not None:
        lines.append(f"Funding: {futures['funding']:.6f}")
    else:
        lines.append("Funding: در دسترس نیست")

    if futures["open_interest"] is not None:
        lines.append(
            f"Open Interest: {futures['open_interest']:,.2f}"
        )
    else:
        lines.append("Open Interest: در دسترس نیست")

    if futures["taker_ratio"] is not None:
        lines.append(f"Taker ratio: {futures['taker_ratio']:.3f}")
    else:
        lines.append("Taker ratio: در دسترس نیست")

    if background["fear_greed"] is not None:
        lines.append(f"Fear & Greed: {background['fear_greed']}/100")
    else:
        lines.append("Fear & Greed: در دسترس نیست")

    if background["market_cap_change"] is not None:
        lines.append(
            "تغییر ارزش کل بازار در ۲۴ ساعت: "
            f"{background['market_cap_change']:+.2f}%"
        )

    lines += [
        "",
        f"زمان گزارش: {now_text()}",
        "این ربات سفارش واقعی ثبت نمی‌کند."
    ]

    return "\n".join(lines)


# =========================================================
# MAIN
# =========================================================

def main():
    print("Starting BTC INTELLIGENCE 5M...")

    analyses = {}

    for tf in TIMEFRAMES:
        candles = get_candles(tf)

        if candles is None:
            telegram_send(
                "⚠️ BTC INTELLIGENCE\n"
                f"داده کندل {tf} دریافت نشد.\n"
                "تصمیم: WAIT — ورود نکن."
            )
            raise RuntimeError(f"Missing candle data: {tf}")

        result = analyze_timeframe(candles)

        if result is None:
            raise RuntimeError(f"Indicator calculation failed: {tf}")

        analyses[tf] = result

    futures = get_futures_context()
    background = get_background_context()

    candidate, score, reasons = decide(
        analyses,
        futures,
        background
    )

    state = load_state()

    signal, new_candle, confirmation_reason = confirm_signal(
        candidate,
        state,
        analyses["5m"]["candle_time"]
    )

    # Do not send duplicate reports for the same candle.
    if not new_candle:
        print("Already processed this closed 5m candle.")
        return

    report = build_report(
        signal,
        score,
        reasons,
        analyses,
        futures,
        background,
        confirmation_reason
    )

    now = int(time.time())
    last_report = int(state.get("last_report_time", 0))
    last_signal = state.get("last_report_signal", "")

    signal_changed = signal != last_signal
    interval_passed = (now - last_report) >= REPORT_INTERVAL * 60

    # Send immediately when a signal changes; otherwise periodic WAIT report.
    should_send = signal_changed or interval_passed

    if should_send:
        sent = telegram_send(report)

        if sent:
            state["last_report_time"] = now
            state["last_report_signal"] = signal
            state["last_reason"] = confirmation_reason

    save_state(state)

    print(report)


if __name__ == "__main__":
    main()
