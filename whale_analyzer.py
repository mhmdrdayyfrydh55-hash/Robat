import os
import json
import time
import base64
import requests
from datetime import datetime, timezone

# ============================================================
# BTC INTELLIGENCE 5M V3
# LONG / SHORT / WAIT
# ============================================================

BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")
CG_KEY = os.getenv("COINGECKO_DEMO_API_KEY", "")

GITHUB_TOKEN = os.getenv("GITHUB_TOKEN", "")
GITHUB_REPOSITORY = os.getenv("GITHUB_REPOSITORY", "")
GITHUB_BRANCH = os.getenv("GITHUB_REF_NAME", "main")

STATE_FILE = "signal_state.json"

BINANCE_SPOT = "https://data-api.binance.vision"
BINANCE_FUTURES = "https://fapi.binance.com"
COINGECKO = "https://api.coingecko.com/api/v3"

SYMBOL = "BTCUSDT"

TIMEFRAMES = ["5m", "15m", "1h", "4h"]

INITIAL_CONFIRMATION = 2
REVERSAL_CONFIRMATION = 3
REPORT_INTERVAL_SECONDS = 30 * 60

LONG_THRESHOLD = 6
SHORT_THRESHOLD = -6

SESSION = requests.Session()
SESSION.headers.update({
    "User-Agent": "BTC-Intelligence-5M/3.0"
})


# ============================================================
# HTTP
# ============================================================

def api_get(url, params=None, headers=None, timeout=15):
    try:
        response = SESSION.get(
            url,
            params=params,
            headers=headers,
            timeout=timeout
        )

        response.raise_for_status()
        return response.json(), None

    except requests.RequestException as exc:
        detail = str(exc)

        try:
            if exc.response is not None:
                detail += " | " + exc.response.text[:250]
        except Exception:
            pass

        return None, detail[:400]

    except Exception as exc:
        return None, str(exc)[:400]


def telegram_send(message):
    if not BOT_TOKEN or not CHAT_ID:
        print("ERROR: Telegram credentials are missing.")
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
            timeout=20
        )

        response.raise_for_status()
        return True

    except Exception as exc:
        print("Telegram error:", str(exc))
        return False


def utc_now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def number(value, default=None):
    try:
        result = float(value)
        if result != result:
            return default
        return result
    except (TypeError, ValueError):
        return default


def price_text(value):
    return f"{value:,.2f}"


# ============================================================
# PERSISTENT STATE - GITHUB
# ============================================================

def default_state():
    return {
        "last_candle": 0,
        "pending_signal": "WAIT",
        "pending_count": 0,
        "confirmed_signal": "WAIT",
        "last_sent_signal": "",
        "last_sent_time": 0
    }


def github_headers():
    return {
        "Authorization": f"Bearer {GITHUB_TOKEN}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28"
    }


def state_url():
    return (
        f"https://api.github.com/repos/{GITHUB_REPOSITORY}"
        f"/contents/{STATE_FILE}"
    )


def load_state():
    state = default_state()

    if not GITHUB_TOKEN or not GITHUB_REPOSITORY:
        print("WARNING: GitHub state storage unavailable.")
        return state

    data, error = api_get(
        state_url(),
        headers=github_headers()
    )

    if error:
        print("State read:", error)
        return state

    if not isinstance(data, dict):
        return state

    try:
        content = base64.b64decode(data["content"]).decode("utf-8")
        saved = json.loads(content)

        if isinstance(saved, dict):
            state.update(saved)

    except Exception as exc:
        print("State decode error:", str(exc))

    return state


def save_state(state):
    if not GITHUB_TOKEN or not GITHUB_REPOSITORY:
        print("ERROR: Cannot persist state without GitHub credentials.")
        return False

    url = state_url()

    for attempt in range(2):
        existing, error = api_get(
            url,
            headers=github_headers()
        )

        payload = {
            "message": "Update BTC Intelligence signal state",
            "content": base64.b64encode(
                json.dumps(
                    state,
                    ensure_ascii=False,
                    indent=2
                ).encode("utf-8")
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

            if response.status_code in (409, 422) and attempt == 0:
                print("State conflict; retrying with latest SHA.")
                time.sleep(2)
                continue

            response.raise_for_status()
            return True

        except Exception as exc:
            print("State save error:", str(exc))
            if attempt == 0:
                time.sleep(2)

    return False


# ============================================================
# BINANCE SPOT CANDLES
# ============================================================

def get_candles(interval, limit=230):
    url = f"{BINANCE_SPOT}/api/v3/klines"

    data, error = api_get(
        url,
        params={
            "symbol": SYMBOL,
            "interval": interval,
            "limit": limit
        }
    )

    if error:
        print(f"Binance {interval} error:", error)
        return None

    if not isinstance(data, list):
        print(f"Invalid candle response: {interval}")
        return None

    now_ms = int(time.time() * 1000)

    # Use only fully closed candles.
    closed = [
        candle for candle in data
        if int(candle[6]) < now_ms
    ]

    if len(closed) < 205:
        print(f"Not enough closed candles: {interval}")
        return None

    try:
        return {
            "time": int(closed[-1][0]),
            "open": [float(c[1]) for c in closed],
            "high": [float(c[2]) for c in closed],
            "low": [float(c[3]) for c in closed],
            "close": [float(c[4]) for c in closed],
            "volume": [float(c[5]) for c in closed],
            "taker_buy": [float(c[9]) for c in closed]
        }

    except Exception as exc:
        print(f"Candle parsing error {interval}:", str(exc))
        return None


# ============================================================
# FUTURES DATA - OPTIONAL CONTEXT
# ============================================================

def get_futures_context():
    result = {
        "funding": None,
        "open_interest": None,
        "taker_ratio": None,
        "errors": []
    }

    requests_to_make = [
        (
            "funding",
            f"{BINANCE_FUTURES}/fapi/v1/fundingRate",
            {"symbol": SYMBOL, "limit": 1}
        ),
        (
            "open_interest",
            f"{BINANCE_FUTURES}/fapi/v1/openInterest",
            {"symbol": SYMBOL}
        ),
        (
            "taker_ratio",
            f"{BINANCE_FUTURES}/futures/data/takerlongshortRatio",
            {
                "symbol": SYMBOL,
                "period": "5m",
                "limit": 2
            }
        )
    ]

    for name, url, params in requests_to_make:
        data, error = api_get(url, params=params)

        if error:
            result["errors"].append(f"{name}: {error}")
            print(f"Futures {name} error:", error)
            continue

        try:
            if name == "funding":
                if isinstance(data, list) and data:
                    result["funding"] = number(
                        data[-1].get("fundingRate")
                    )

            elif name == "open_interest":
                if isinstance(data, dict):
                    result["open_interest"] = number(
                        data.get("openInterest")
                    )

            elif name == "taker_ratio":
                if isinstance(data, list) and data:
                    result["taker_ratio"] = number(
                        data[-1].get("buySellRatio")
                    )

        except Exception as exc:
            result["errors"].append(f"{name}: {str(exc)}")

    return result


# ============================================================
# BACKGROUND MARKET DATA
# ============================================================

def get_background_context():
    result = {
        "fear_greed": None,
        "market_cap_change": None,
        "errors": []
    }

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
            result["errors"].append("Fear & Greed invalid response")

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
            result["market_cap_change"] = number(
                data["data"]["market_cap_change_percentage_24h_usd"]
            )
        except Exception:
            result["errors"].append("CoinGecko invalid response")

    return result


# ============================================================
# TECHNICAL INDICATORS
# ============================================================

def ema(values, period):
    if len(values) < period:
        return None

    current = sum(values[:period]) / period
    multiplier = 2.0 / (period + 1)

    for value in values[period:]:
        current = (
            value * multiplier
            + current * (1.0 - multiplier)
        )

    return current


def rsi(values, period=14):
    if len(values) < period + 1:
        return None

    changes = [
        values[i] - values[i - 1]
        for i in range(1, len(values))
    ]

    gains = [max(change, 0) for change in changes]
    losses = [max(-change, 0) for change in changes]

    average_gain = sum(gains[:period]) / period
    average_loss = sum(losses[:period]) / period

    for i in range(period, len(changes)):
        average_gain = (
            average_gain * (period - 1) + gains[i]
        ) / period

        average_loss = (
            average_loss * (period - 1) + losses[i]
        ) / period

    if average_loss == 0:
        return 100.0

    relative_strength = average_gain / average_loss
    return 100.0 - (100.0 / (1.0 + relative_strength))


def atr(candles, period=14):
    high = candles["high"]
    low = candles["low"]
    close = candles["close"]

    true_ranges = []

    for i in range(1, len(close)):
        true_ranges.append(max(
            high[i] - low[i],
            abs(high[i] - close[i - 1]),
            abs(low[i] - close[i - 1])
        ))

    if len(true_ranges) < period:
        return None

    value = sum(true_ranges[:period]) / period

    for item in true_ranges[period:]:
        value = (
            value * (period - 1) + item
        ) / period

    return value


def macd_direction(values):
    if len(values) < 40:
        return 0

    current_macd = ema(values, 12) - ema(values, 26)
    previous_values = values[:-1]

    previous_macd = (
        ema(previous_values, 12)
        - ema(previous_values, 26)
    )

    if current_macd > previous_macd:
        return 1

    if current_macd < previous_macd:
        return -1

    return 0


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

    if any(value is None for value in (
        ema20, ema50, ema200, rsi_value, atr_value
    )):
        return None

    score = 0
    reasons = []

    # Price vs EMA20
    if price > ema20:
        score += 1
        reasons.append("قیمت بالای EMA20")
    elif price < ema20:
        score -= 1
        reasons.append("قیمت زیر EMA20")

    # EMA20 vs EMA50
    if ema20 > ema50:
        score += 1
        reasons.append("EMA20 بالای EMA50")
    elif ema20 < ema50:
        score -= 1
        reasons.append("EMA20 زیر EMA50")

    # Price vs EMA200
    if price > ema200:
        score += 1
        reasons.append("قیمت بالای EMA200")
    elif price < ema200:
        score -= 1
        reasons.append("قیمت زیر EMA200")

    # RSI momentum
    if 52 <= rsi_value <= 68:
        score += 1
        reasons.append("RSI به نفع خریداران")
    elif 32 <= rsi_value <= 48:
        score -= 1
        reasons.append("RSI به نفع فروشندگان")

    # MACD momentum
    macd = macd_direction(close)

    if macd > 0:
        score += 1
        reasons.append("شتاب MACD مثبت")
    elif macd < 0:
        score -= 1
        reasons.append("شتاب MACD منفی")

    # Volume and taker-buy pressure
    average_volume = sum(volume[-21:-1]) / 20
    volume_ratio = (
        volume[-1] / average_volume
        if average_volume > 0 else 0
    )

    buy_ratio = (
        taker_buy[-1] / volume[-1]
        if volume[-1] > 0 else 0.5
    )

    if volume_ratio >= 1.15:
        if buy_ratio >= 0.56:
            score += 1
            reasons.append("حجم بالا همراه فشار خرید")
        elif buy_ratio <= 0.44:
            score -= 1
            reasons.append("حجم بالا همراه فشار فروش")

    return {
        "time": candles["time"],
        "price": price,
        "ema20": ema20,
        "ema50": ema50,
        "ema200": ema200,
        "rsi": rsi_value,
        "atr": atr_value,
        "volume_ratio": volume_ratio,
        "buy_ratio": buy_ratio,
        "score": score,
        "reasons": reasons
    }


# ============================================================
# FINAL DECISION
# ============================================================

def decide(analyses, futures, background):
    five = analyses["5m"]
    fifteen = analyses["15m"]
    hourly = analyses["1h"]
    four_hour = analyses["4h"]

    higher_score = hourly["score"] + four_hour["score"]

    total_score = (
        five["score"] * 2
        + fifteen["score"]
        + hourly["score"]
        + four_hour["score"]
    )

    reasons = []

    if five["score"] >= 2:
        reasons.append("ساختار ۵ دقیقه‌ای صعودی است")
    elif five["score"] <= -2:
        reasons.append("ساختار ۵ دقیقه‌ای نزولی است")
    else:
        reasons.append("ساختار ۵ دقیقه‌ای هنوز ضعیف یا نامشخص است")

    if fifteen["score"] > 0:
        reasons.append("تایم‌فریم ۱۵ دقیقه به نفع خریداران است")
    elif fifteen["score"] < 0:
        reasons.append("تایم‌فریم ۱۵ دقیقه به نفع فروشندگان است")
    else:
        reasons.append("تایم‌فریم ۱۵ دقیقه خنثی است")

    if higher_score >= 2:
        reasons.append("مجموع روند ۱ و ۴ ساعته صعودی است")
    elif higher_score <= -2:
        reasons.append("مجموع روند ۱ و ۴ ساعته نزولی است")
    else:
        reasons.append("تایم‌فریم‌های بالاتر هم‌جهت نیستند")

    # Futures and sentiment are contextual confirmations.
    if futures["funding"] is not None:
        if futures["funding"] > 0.0005:
            reasons.append("Funding مثبت و نسبتاً بالا است")
        elif futures["funding"] < -0.0005:
            reasons.append("Funding منفی است")

    if futures["taker_ratio"] is not None:
        if futures["taker_ratio"] > 1.15:
            reasons.append("Taker Ratio فشار خرید را نشان می‌دهد")
        elif futures["taker_ratio"] < 0.87:
            reasons.append("Taker Ratio فشار فروش را نشان می‌دهد")

    if background["fear_greed"] is not None:
        fg = background["fear_greed"]

        if fg <= 20:
            reasons.append("شاخص احساسات در محدوده ترس شدید است")
        elif fg >= 80:
            reasons.append("شاخص احساسات در محدوده طمع شدید است")

    if (
        five["score"] >= 2
        and fifteen["score"] >= 1
        and higher_score >= 2
        and total_score >= LONG_THRESHOLD
    ):
        candidate = "LONG"

    elif (
        five["score"] <= -2
        and fifteen["score"] <= -1
        and higher_score <= -2
        and total_score <= SHORT_THRESHOLD
    ):
        candidate = "SHORT"

    else:
        candidate = "WAIT"

    return candidate, total_score, reasons


# ============================================================
# CONFIRMATION AND ANTI-FLIP LOGIC
# ============================================================

def confirm_signal(candidate, state, candle_time):
    if candle_time == int(state.get("last_candle", 0)):
        return "WAIT", False, "این کندل قبلاً پردازش شده است."

    state["last_candle"] = candle_time

    confirmed = state.get("confirmed_signal", "WAIT")
    pending = state.get("pending_signal", "WAIT")
    pending_count = int(state.get("pending_count", 0))

    if candidate == "WAIT":
        state["pending_signal"] = "WAIT"
        state["pending_count"] = 0

        return (
            "WAIT",
            True,
            "شرایط ورود کامل نیست یا تایم‌فریم‌ها هم‌جهت نیستند."
        )

    # Existing confirmed direction remains valid.
    if candidate == confirmed and confirmed in ("LONG", "SHORT"):
        state["pending_signal"] = "WAIT"
        state["pending_count"] = 0

        return (
            confirmed,
            True,
            "جهت قبلی همچنان با شرایط فعلی تأیید می‌شود."
        )

    if candidate == pending:
        pending_count += 1
    else:
        pending = candidate
        pending_count = 1

    state["pending_signal"] = pending
    state["pending_count"] = pending_count

    if confirmed in ("LONG", "SHORT") and candidate != confirmed:
        required = REVERSAL_CONFIRMATION
    else:
        required = INITIAL_CONFIRMATION

    if pending_count < required:
        return (
            "WAIT",
            True,
            f"جهت {candidate} هنوز تأیید نشده "
            f"({pending_count}/{required} کندل)."
        )

    state["confirmed_signal"] = candidate
    state["pending_signal"] = "WAIT"
    state["pending_count"] = 0

    return (
        candidate,
        True,
        f"جهت {candidate} با {required} کندل بسته‌شده تأیید شد."
    )


# ============================================================
# TELEGRAM REPORT
# ============================================================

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
        stop = None
        target1 = None
        target2 = None

    lines = [
        "🐋 BTC INTELLIGENCE 5M V3",
        "━━━━━━━━━━━━━━━━━━",
        f"تصمیم نهایی: {title}",
        f"قیمت BTC: {price_text(price)} USDT",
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
        "🧠 دلایل تصمیم:"
    ]

    for reason in reasons[:8]:
        lines.append("• " + reason)

    lines.append("• " + confirmation_reason)

    lines += [
        "",
        "📈 اطلاعات تکنیکال ۵ دقیقه:",
        f"RSI: {five['rsi']:.2f}",
        f"EMA20: {price_text(five['ema20'])}",
        f"EMA50: {price_text(five['ema50'])}",
        f"EMA200: {price_text(five['ema200'])}",
        f"ATR: {five['atr']:.2f}",
        f"نسبت حجم: {five['volume_ratio']:.2f}x",
        f"فشار خرید کندل: {five['buy_ratio'] * 100:.1f}%"
    ]

    if signal in ("LONG", "SHORT"):
        lines += [
            "",
            "📍 سطوح محاسباتی بر اساس ATR:",
            f"حد ضرر تخمینی: {price_text(stop)}",
            f"هدف اول تخمینی: {price_text(target1)}",
            f"هدف دوم تخمینی: {price_text(target2)}"
        ]

    lines += [
        "",
        "🌐 اطلاعات تکمیلی بازار:"
    ]

    if futures["funding"] is not None:
        lines.append(f"Funding: {futures['funding']:.6f}")
    else:
        lines.append("Funding: دریافت نشد")

    if futures["open_interest"] is not None:
        lines.append(
            f"Open Interest: {futures['open_interest']:,.2f}"
        )
    else:
        lines.append("Open Interest: دریافت نشد")

    if futures["taker_ratio"] is not None:
        lines.append(
            f"Taker Ratio: {futures['taker_ratio']:.3f}"
        )
    else:
        lines.append("Taker Ratio: دریافت نشد")

    if background["fear_greed"] is not None:
        lines.append(
            f"Fear & Greed: {background['fear_greed']}/100"
        )
    else:
        lines.append("Fear & Greed: دریافت نشد")

    if background["market_cap_change"] is not None:
        lines.append(
            "تغییر ارزش بازار در ۲۴ ساعت: "
            f"{background['market_cap_change']:+.2f}%"
        )
    else:
        lines.append("CoinGecko: دریافت نشد")

    lines += [
        "",
        f"زمان گزارش: {utc_now()}",
        "این ربات سفارش واقعی ثبت نمی‌کند."
    ]

    return "\n".join(lines)


# ============================================================
# MAIN
# ============================================================

def main():
    print("Starting BTC INTELLIGENCE 5M V3...")

    if not BOT_TOKEN or not CHAT_ID:
        raise RuntimeError("Telegram secrets are missing.")

    analyses = {}

    # All four candle timeframes are mandatory.
    for timeframe in TIMEFRAMES:
        candles = get_candles(timeframe)

        if candles is None:
            message = (
                "⚠️ BTC INTELLIGENCE V3\n"
                f"داده کندل {timeframe} دریافت نشد.\n"
                "تصمیم ایمن: WAIT — وارد معامله نشو."
            )
            telegram_send(message)
            raise RuntimeError(
                f"Required candle data unavailable: {timeframe}"
            )

        result = analyze_timeframe(candles)

        if result is None:
            raise RuntimeError(
                f"Indicator calculation failed: {timeframe}"
            )

        analyses[timeframe] = result

    # Optional market context.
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
        analyses["5m"]["time"]
    )

    if not new_candle:
        print("This closed candle was already processed.")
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

    last_sent_signal = state.get("last_sent_signal", "")
    last_sent_time = int(state.get("last_sent_time", 0))

    signal_changed = signal != last_sent_signal

    interval_passed = (
        now - last_sent_time >= REPORT_INTERVAL_SECONDS
    )

    # Send immediately when the decision changes.
    # Otherwise send a periodic status every 30 minutes.
    should_send = signal_changed or interval_passed

    if should_send:
        if telegram_send(report):
            state["last_sent_signal"] = signal
            state["last_sent_time"] = now

    if not save_state(state):
        print("WARNING: State could not be saved.")

    print(report)


if __name__ == "__main__":
    main()
