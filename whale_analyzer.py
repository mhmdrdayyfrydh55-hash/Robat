
import os
import json
import time
import base64
import requests
from datetime import datetime, timezone

# ============================================================
# BTC INTELLIGENCE 5M V3 - BYBIT FUTURES CONTEXT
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
BYBIT = "https://api.bybit.com"
COINGECKO = "https://api.coingecko.com/api/v3"

SYMBOL = "BTCUSDT"
TIMEFRAMES = ["5m", "15m", "1h", "4h"]

INITIAL_CONFIRMATION = 2
REVERSAL_CONFIRMATION = 3
REPORT_INTERVAL_SECONDS = 30 * 60

LONG_THRESHOLD = 7
SHORT_THRESHOLD = -7

SESSION = requests.Session()
SESSION.headers.update({"User-Agent": "BTC-Intelligence-5M-V3"})


# ============================================================
# HTTP
# ============================================================

def api_get(url, params=None, headers=None, timeout=15):
    try:
        r = SESSION.get(
            url, params=params, headers=headers, timeout=timeout
        )
        r.raise_for_status()
        return r.json(), None
    except Exception as exc:
        detail = str(exc)
        try:
            if getattr(exc, "response", None) is not None:
                detail += " | " + exc.response.text[:250]
        except Exception:
            pass
        return None, detail[:400]


def telegram_send(message):
    if not BOT_TOKEN or not CHAT_ID:
        print("Telegram credentials missing.")
        return False

    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    try:
        r = SESSION.post(
            url,
            json={
                "chat_id": CHAT_ID,
                "text": message,
                "disable_web_page_preview": True
            },
            timeout=20
        )
        r.raise_for_status()
        return True
    except Exception as exc:
        print("Telegram error:", exc)
        return False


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


def utc_now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


# ============================================================
# GITHUB PERSISTENT STATE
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

    data, error = api_get(state_url(), headers=github_headers())
    if error:
        print("State read:", error)
        return state

    try:
        content = base64.b64decode(data["content"]).decode("utf-8")
        saved = json.loads(content)
        if isinstance(saved, dict):
            state.update(saved)
    except Exception as exc:
        print("State decode error:", exc)

    return state


def save_state(state):
    if not GITHUB_TOKEN or not GITHUB_REPOSITORY:
        print("ERROR: Cannot persist state.")
        return False

    url = state_url()

    for attempt in range(3):
        existing, error = api_get(url, headers=github_headers())

        payload = {
            "message": "Update BTC Intelligence signal state",
            "content": base64.b64encode(
                json.dumps(
                    state, ensure_ascii=False, indent=2
                ).encode("utf-8")
            ).decode("ascii"),
            "branch": GITHUB_BRANCH
        }

        if isinstance(existing, dict) and existing.get("sha"):
            payload["sha"] = existing["sha"]

        try:
            r = SESSION.put(
                url,
                headers=github_headers(),
                json=payload,
                timeout=20
            )

            if r.status_code in (409, 422) and attempt < 2:
                time.sleep(2)
                continue

            r.raise_for_status()
            return True

        except Exception as exc:
            print("State save error:", exc)
            time.sleep(2)

    return False


# ============================================================
# BINANCE SPOT CLOSED CANDLES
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
        return None

    now_ms = int(time.time() * 1000)
    closed = [c for c in data if int(c[6]) < now_ms]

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
        print("Candle parse error:", exc)
        return None


# ============================================================
# BYBIT FUTURES DATA
# Funding: Bybit linear ticker
# Open Interest: Bybit 5-minute history
# Taker ratio: volume of recent public Buy/Sell trades
# ============================================================

def bybit_get(path, params):
    data, error = api_get(
        f"{BYBIT}{path}",
        params=params,
        timeout=15
    )

    if error:
        return None, error

    if not isinstance(data, dict) or data.get("retCode") != 0:
        return None, str(data)[:300]

    return data.get("result", {}), None


def get_futures_context():
    result = {
        "funding": None,
        "open_interest": None,
        "oi_change": None,
        "taker_ratio": None,
        "trade_count": 0,
        "errors": []
    }

    # Funding and current Open Interest snapshot
    ticker, error = bybit_get(
        "/v5/market/tickers",
        {"category": "linear", "symbol": SYMBOL}
    )

    if error:
        result["errors"].append("ticker: " + error)
        print("Bybit ticker error:", error)
    else:
        try:
            item = ticker["list"][0]
            result["funding"] = number(item.get("fundingRate"))
            if result["open_interest"] is None:
                result["open_interest"] = number(
                    item.get("openInterest")
                )
        except Exception as exc:
            result["errors"].append("ticker parse: " + str(exc))

    # Open Interest history, 5-minute interval
    oi, error = bybit_get(
        "/v5/market/open-interest",
        {
            "category": "linear",
            "symbol": SYMBOL,
            "intervalTime": "5min",
            "limit": 2
        }
    )

    if error:
        result["errors"].append("open_interest: " + error)
        print("Bybit open interest error:", error)
    else:
        try:
            rows = oi.get("list", [])
            if rows:
                rows = sorted(
                    rows, key=lambda x: int(x["timestamp"])
                )
                latest = number(rows[-1].get("openInterest"))
                if latest is not None:
                    result["open_interest"] = latest

                if len(rows) >= 2:
                    previous = number(
                        rows[-2].get("openInterest")
                    )
                    if previous and latest is not None:
                        result["oi_change"] = (
                            (latest - previous) / previous
                        ) * 100
        except Exception as exc:
            result["errors"].append("OI parse: " + str(exc))

    # Recent public futures trades. This is a recent-trades
    # sample ratio, not a full historical 5-minute aggregate.
    trades, error = bybit_get(
        "/v5/market/recent-trade",
        {
            "category": "linear",
            "symbol": SYMBOL,
            "limit": 200
        }
    )

    if error:
        result["errors"].append("trades: " + error)
        print("Bybit trades error:", error)
    else:
        try:
            rows = trades.get("list", [])
            buy_volume = 0.0
            sell_volume = 0.0

            for trade in rows:
                size = number(trade.get("size"), 0.0) or 0.0
                side = trade.get("side", "").lower()

                if side == "buy":
                    buy_volume += size
                elif side == "sell":
                    sell_volume += size

            result["trade_count"] = len(rows)

            if sell_volume > 0:
                result["taker_ratio"] = buy_volume / sell_volume
        except Exception as exc:
            result["errors"].append("trades parse: " + str(exc))

    return result


# ============================================================
# BACKGROUND DATA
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
            result["errors"].append("Fear & Greed invalid")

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
            result["errors"].append("CoinGecko invalid")

    return result


# ============================================================
# INDICATORS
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

    gains = [max(x, 0) for x in changes]
    losses = [max(-x, 0) for x in changes]

    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period

    for i in range(period, len(changes)):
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
    high = candles["high"]
    low = candles["low"]
    close = candles["close"]

    ranges = []
    for i in range(1, len(close)):
        ranges.append(max(
            high[i] - low[i],
            abs(high[i] - close[i - 1]),
            abs(low[i] - close[i - 1])
        ))

    if len(ranges) < period:
        return None

    value = sum(ranges[:period]) / period

    for item in ranges[period:]:
        value = (
            value * (period - 1) + item
        ) / period

    return value


def macd_direction(values):
    if len(values) < 40:
        return 0

    current = ema(values, 12) - ema(values, 26)
    previous = values[:-1]
    prior = ema(previous, 12) - ema(previous, 26)

    if current > prior:
        return 1
    if current < prior:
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

    if any(x is None for x in (
        ema20, ema50, ema200, rsi_value, atr_value
    )):
        return None

    score = 0
    reasons = []

    if price > ema20:
        score += 1
        reasons.append("قیمت بالای EMA20")
    elif price < ema20:
        score -= 1
        reasons.append("قیمت زیر EMA20")

    if ema20 > ema50:
        score += 1
        reasons.append("EMA20 بالای EMA50")
    elif ema20 < ema50:
        score -= 1
        reasons.append("EMA20 زیر EMA50")

    if price > ema200:
        score += 1
        reasons.append("قیمت بالای EMA200")
    elif price < ema200:
        score -= 1
        reasons.append("قیمت زیر EMA200")

    if 52 <= rsi_value <= 68:
        score += 1
        reasons.append("قدرت نسبی خریداران")
    elif 32 <= rsi_value <= 48:
        score -= 1
        reasons.append("قدرت نسبی فروشندگان")

    macd = macd_direction(close)
    if macd > 0:
        score += 1
        reasons.append("شتاب MACD مثبت")
    elif macd < 0:
        score -= 1
        reasons.append("شتاب MACD منفی")

    avg_volume = sum(volume[-21:-1]) / 20
    volume_ratio = (
        volume[-1] / avg_volume if avg_volume > 0 else 0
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
        reasons.append("ساختار ۵ دقیقه‌ای ضعیف یا خنثی است")

    if fifteen["score"] >= 2:
        reasons.append("تایم‌فریم ۱۵ دقیقه صعودی است")
    elif fifteen["score"] <= -2:
        reasons.append("تایم‌فریم ۱۵ دقیقه نزولی است")
    else:
        reasons.append("تایم‌فریم ۱۵ دقیقه خنثی است")

    if higher_score >= 2:
        reasons.append("روند تایم‌فریم‌های بالاتر صعودی است")
    elif higher_score <= -2:
        reasons.append("روند تایم‌فریم‌های بالاتر نزولی است")
    else:
        reasons.append("روند تایم‌فریم‌های بالاتر هم‌جهت نیست")

    funding = futures["funding"]
    if funding is not None:
        if funding > 0.0005:
            reasons.append("Funding مثبت و نسبتاً بالا است")
        elif funding < -0.0005:
            reasons.append("Funding منفی است")

    taker = futures["taker_ratio"]
    if taker is not None:
        if taker >= 1.15:
            reasons.append("معاملات اخیر Bybit فشار خرید دارند")
        elif taker <= 0.87:
            reasons.append("معاملات اخیر Bybit فشار فروش دارند")

    oi_change = futures["oi_change"]
    if oi_change is not None:
        reasons.append(f"تغییر Open Interest پنج دقیقه‌ای: {oi_change:+.2f}%")

    fg = background["fear_greed"]
    if fg is not None:
        if fg <= 20:
            reasons.append("بازار در محدوده ترس شدید است")
        elif fg >= 80:
            reasons.append("بازار در محدوده طمع شدید است")

    # Entry requires alignment, not score alone.
    if (
        five["score"] >= 3
        and fifteen["score"] >= 2
        and higher_score >= 2
        and total_score >= LONG_THRESHOLD
    ):
        candidate = "LONG"

    elif (
        five["score"] <= -3
        and fifteen["score"] <= -2
        and higher_score <= -2
        and total_score <= SHORT_THRESHOLD
    ):
        candidate = "SHORT"

    else:
        candidate = "WAIT"

    return candidate, total_score, reasons


# ============================================================
# ANTI-FLIP CONFIRMATION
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
            "شرایط ورود کامل نیست؛ فعلاً وارد معامله نشو."
        )

    if candidate == confirmed and confirmed in ("LONG", "SHORT"):
        state["pending_signal"] = "WAIT"
        state["pending_count"] = 0
        return (
            confirmed,
            True,
            "جهت قبلی همچنان تأیید می‌شود."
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
            f"تأیید {candidate}: {pending_count}/{required} کندل بسته‌شده."
        )

    state["confirmed_signal"] = candidate
    state["pending_signal"] = "WAIT"
    state["pending_count"] = 0

    return (
        candidate,
        True,
        f"{candidate} با {required} کندل بسته‌شده تأیید شد."
    )


# ============================================================
# TELEGRAM REPORT
# ============================================================

def timeframe_label(score):
    if score >= 2:
        return "صعودی"
    if score <= -2:
        return "نزولی"
    return "خنثی / ضعیف"


def build_report(
    signal, score, reasons, analyses,
    futures, background, confirmation_reason
):
    five = analyses["5m"]
    price = five["price"]
    atr_value = five["atr"]

    if signal == "LONG":
        title = "🟢 خرید — LONG"
        stop = price - 1.5 * atr_value
        target1 = price + 1.5 * atr_value
        target2 = price + 2.5 * atr_value

    elif signal == "SHORT":
        title = "🔴 فروش — SHORT"
        stop = price + 1.5 * atr_value
        target1 = price - 1.5 * atr_value
        target2 = price - 2.5 * atr_value

    else:
        title = "⚪ وایسا صبر کن — WAIT"
        stop = target1 = target2 = None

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
        lines.append(
            f"{tf}: {timeframe_label(item['score'])} "
            f"| امتیاز {item['score']:+d}"
        )

    lines += ["", "🧠 دلایل تصمیم:"]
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
        f"فشار خرید کندل بایننس: {five['buy_ratio'] * 100:.1f}%"
    ]

    if signal in ("LONG", "SHORT"):
        lines += [
            "",
            "📍 سطوح تخمینی بر اساس ATR:",
            f"حد ضرر: {price_text(stop)}",
            f"هدف اول: {price_text(target1)}",
            f"هدف دوم: {price_text(target2)}"
        ]

    lines += ["", "🌐 اطلاعات فیوچرز Bybit:"]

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

    if futures["oi_change"] is not None:
        lines.append(
            f"تغییر Open Interest: {futures['oi_change']:+.2f}%"
        )

    if futures["taker_ratio"] is not None:
        lines.append(
            f"Taker Buy/Sell Ratio: {futures['taker_ratio']:.3f}"
        )
        lines.append(
            f"تعداد معاملات نمونه Bybit: {futures['trade_count']}"
        )
    else:
        lines.append("Taker Ratio: دریافت نشد")

    lines += ["", "🌍 اطلاعات عمومی بازار:"]

    if background["fear_greed"] is not None:
        lines.append(
            f"Fear & Greed: {background['fear_greed']}/100"
        )
    else:
        lines.append("Fear & Greed: دریافت نشد")

    if background["market_cap_change"] is not None:
        lines.append(
            "تغییر ارزش بازار ۲۴ ساعت: "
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

    for timeframe in TIMEFRAMES:
        candles = get_candles(timeframe)

        if candles is None:
            telegram_send(
                "⚠️ BTC INTELLIGENCE V3\n"
                f"داده کندل {timeframe} دریافت نشد.\n"
                "تصمیم ایمن: WAIT — وارد معامله نشو."
            )
            raise RuntimeError(
                f"Required candle data unavailable: {timeframe}"
            )

        result = analyze_timeframe(candles)
        if result is None:
            raise RuntimeError(
                f"Indicator calculation failed: {timeframe}"
            )

        analyses[timeframe] = result

    futures = get_futures_context()
    background = get_background_context()

    candidate, score, reasons = decide(
        analyses, futures, background
    )

    state = load_state()

    signal, new_candle, confirmation_reason = confirm_signal(
        candidate,
        state,
        analyses["5m"]["time"]
    )

    if not new_candle:
        print("This candle was already processed.")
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
    last_signal = state.get("last_sent_signal", "")
    last_time = int(state.get("last_sent_time", 0))

    signal_changed = signal != last_signal
    interval_passed = (
        now - last_time >= REPORT_INTERVAL_SECONDS
    )

    if signal_changed or interval_passed:
        if telegram_send(report):
            state["last_sent_signal"] = signal
            state["last_sent_time"] = now

    if not save_state(state):
        print("WARNING: State could not be saved.")

    print(report)


if __name__ == "__main__":
    main()
