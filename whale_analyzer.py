
import os
import json
import time
import base64
import requests
from datetime import datetime, timezone

# =========================================================
# BTC INTELLIGENCE 5M V2
# Technical + Fundamental + Psychology
# Closed candles + Anti Flip + Persistent State
# =========================================================

BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")
CG_KEY = os.getenv("COINGECKO_DEMO_API_KEY", "")

GITHUB_TOKEN = os.getenv("GITHUB_TOKEN", "")
GITHUB_REPOSITORY = os.getenv(
    "GITHUB_REPOSITORY",
    "mhmdrdayyfrydh55-hash/Robat"
)
GITHUB_BRANCH = os.getenv("GITHUB_REF_NAME", "main")

STATE_FILE = "btc_intelligence_state.json"
SYMBOL = "BTCUSDT"

BINANCE = "https://data-api.binance.vision"
FUTURES = "https://fapi.binance.com"
COINGECKO = "https://api.coingecko.com/api/v3"

TIMEFRAMES = {
    "5m": 0.40,
    "15m": 0.25,
    "1h": 0.20,
    "4h": 0.15
}

MIN_SIGNAL = 0.22
MIN_TF5 = 0.15
CONFIRM_BARS = 2
MIN_SWITCH_SECONDS = 900
REPORT_INTERVAL = 1800

HEADERS = {
    "User-Agent": "BTC-INTELLIGENCE-5M/2.0"
}

session = requests.Session()
session.headers.update(HEADERS)


# =========================================================
# HTTP
# =========================================================

def get_json(url, params=None, headers=None, timeout=15):
    try:
        r = session.get(
            url,
            params=params,
            headers=headers,
            timeout=timeout
        )
        r.raise_for_status()
        return r.json()
    except Exception as e:
        print("HTTP ERROR:", url, str(e))
        return None


# =========================================================
# TELEGRAM
# =========================================================

def telegram(message):
    if not BOT_TOKEN or not CHAT_ID:
        raise RuntimeError("Telegram credentials missing")

    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"

    try:
        for i in range(0, len(message), 3900):
            r = requests.post(
                url,
                json={
                    "chat_id": CHAT_ID,
                    "text": message[i:i + 3900],
                    "disable_web_page_preview": True
                },
                timeout=20
            )
            r.raise_for_status()

            result = r.json()
            if not result.get("ok"):
                raise RuntimeError("Telegram rejected message")

        return True

    except Exception as e:
        print("TELEGRAM ERROR:", e)
        return False


# =========================================================
# STATE
# =========================================================

def empty_state():
    return {
        "signal": "NEUTRAL",
        "pending": "",
        "pending_count": 0,
        "pending_candle": 0,
        "last_change": 0,
        "last_report": 0,
        "last_report_signal": "",
        "last_oi": None,
        "last_price": None,
        "last_processed_candle": 0
    }


def load_state():
    state = empty_state()

    if not GITHUB_TOKEN:
        try:
            with open(STATE_FILE, "r", encoding="utf-8") as f:
                state.update(json.load(f))
        except FileNotFoundError:
            pass
        except Exception as e:
            raise RuntimeError(f"Local state error: {e}")

        return state, None

    url = (
        f"https://api.github.com/repos/{GITHUB_REPOSITORY}"
        f"/contents/{STATE_FILE}"
    )

    r = requests.get(
        url,
        headers={
            "Authorization": f"Bearer {GITHUB_TOKEN}",
            "Accept": "application/vnd.github+json"
        },
        params={"ref": GITHUB_BRANCH},
        timeout=20
    )

    if r.status_code == 404:
        return state, None

    r.raise_for_status()

    data = r.json()
    content = base64.b64decode(
        data["content"]
    ).decode("utf-8")

    state.update(json.loads(content))

    return state, data["sha"]


def save_state(state, sha):
    content = json.dumps(
        state,
        ensure_ascii=False,
        indent=2
    )

    if not GITHUB_TOKEN:
        with open(STATE_FILE, "w", encoding="utf-8") as f:
            f.write(content)

        print("WARNING: State is local only.")
        return

    url = (
        f"https://api.github.com/repos/{GITHUB_REPOSITORY}"
        f"/contents/{STATE_FILE}"
    )

    payload = {
        "message": "Update BTC Intelligence state",
        "content": base64.b64encode(
            content.encode("utf-8")
        ).decode(),
        "branch": GITHUB_BRANCH
    }

    if sha:
        payload["sha"] = sha

    r = requests.put(
        url,
        headers={
            "Authorization": f"Bearer {GITHUB_TOKEN}",
            "Accept": "application/vnd.github+json"
        },
        json=payload,
        timeout=20
    )

    r.raise_for_status()
    print("STATE SAVED")


# =========================================================
# BINANCE CLOSED CANDLES
# =========================================================

def get_candles(interval, limit=300):
    data = get_json(
        BINANCE + "/api/v3/klines",
        {
            "symbol": SYMBOL,
            "interval": interval,
            "limit": limit
        }
    )

    if not isinstance(data, list) or len(data) < 201:
        return None

    now_ms = int(time.time() * 1000)

    candles = []

    for x in data:
        open_time = int(x[0])
        close_time = int(x[6])

        # فقط کندل کاملاً بسته شده
        if close_time >= now_ms:
            continue

        candles.append({
            "time": open_time,
            "close_time": close_time,
            "open": float(x[1]),
            "high": float(x[2]),
            "low": float(x[3]),
            "close": float(x[4]),
            "volume": float(x[5]),
            "buy_volume": float(x[9])
        })

    if len(candles) < 200:
        return None

    return candles


# =========================================================
# TECHNICAL INDICATORS
# =========================================================

def ema(values, period):
    if len(values) < period:
        return None

    result = sum(values[:period]) / period
    alpha = 2 / (period + 1)

    for value in values[period:]:
        result = (
            value * alpha
            + result * (1 - alpha)
        )

    return result


def rsi(values, period=14):
    if len(values) <= period:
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
        return 50 if avg_gain == 0 else 100

    rs = avg_gain / avg_loss
    return 100 - 100 / (1 + rs)


def atr(candles, period=14):
    if len(candles) < period + 1:
        return None

    tr = []

    for i in range(1, len(candles)):
        c = candles[i]
        previous = candles[i - 1]["close"]

        tr.append(max(
            c["high"] - c["low"],
            abs(c["high"] - previous),
            abs(c["low"] - previous)
        ))

    return sum(tr[-period:]) / period


def vwap(candles, period=50):
    subset = candles[-period:]

    pv = 0
    total_volume = 0

    for c in subset:
        typical = (
            c["high"] + c["low"] + c["close"]
        ) / 3

        pv += typical * c["volume"]
        total_volume += c["volume"]

    if total_volume <= 0:
        return None

    return pv / total_volume


def macd_histogram(values):
    if len(values) < 50:
        return None

    alpha_fast = 2 / 13
    alpha_slow = 2 / 27

    fast = sum(values[:12]) / 12
    slow = sum(values[:26]) / 26

    series = []

    for value in values:
        fast = (
            value * alpha_fast
            + fast * (1 - alpha_fast)
        )

        slow = (
            value * alpha_slow
            + slow * (1 - alpha_slow)
        )

        series.append(fast - slow)

    signal = ema(series, 9)

    if signal is None:
        return None

    return series[-1] - signal


# =========================================================
# MARKET STRUCTURE
# =========================================================

def candle_structure(candles):
    recent = candles[-21:-1]
    last = candles[-1]

    resistance = max(c["high"] for c in recent)
    support = min(c["low"] for c in recent)

    candle_range = max(
        last["high"] - last["low"],
        1e-12
    )

    body_ratio = abs(
        last["close"] - last["open"]
    ) / candle_range

    upper_wick = (
        last["high"]
        - max(last["open"], last["close"])
    ) / candle_range

    lower_wick = (
        min(last["open"], last["close"])
        - last["low"]
    ) / candle_range

    return {
        "support": support,
        "resistance": resistance,
        "bull_break": last["close"] > resistance,
        "bear_break": last["close"] < support,
        "body_ratio": body_ratio,
        "upper_wick": upper_wick,
        "lower_wick": lower_wick
    }


# =========================================================
# TIMEFRAME ANALYSIS
# =========================================================

def analyze_timeframe(candles):
    if not candles or len(candles) < 200:
        raise RuntimeError("Insufficient candle history")

    closes = [c["close"] for c in candles]
    volumes = [c["volume"] for c in candles]

    price = closes[-1]

    e9 = ema(closes, 9)
    e20 = ema(closes, 20)
    e50 = ema(closes, 50)
    e200 = ema(closes, 200)

    rv = rsi(closes)
    mh = macd_histogram(closes)
    av = atr(candles)
    vw = vwap(candles)

    if any(x is None for x in [
        e9, e20, e50, e200, rv, mh, av, vw
    ]):
        raise RuntimeError("Indicator calculation failed")

    avg_volume = sum(volumes[-21:-1]) / 20

    volume_ratio = (
        volumes[-1] / avg_volume
        if avg_volume > 0 else 0
    )

    structure = candle_structure(candles)

    score = 0.0

    # EMA trend
    score += 0.18 if e9 > e20 else -0.18
    score += 0.18 if e20 > e50 else -0.18
    score += 0.14 if price > e200 else -0.14

    # RSI
    if 52 <= rv <= 70:
        score += 0.13
    elif 30 <= rv < 48:
        score -= 0.13
    elif rv > 75:
        score -= 0.04
    elif rv < 25:
        score += 0.04

    # MACD
    score += 0.13 if mh > 0 else -0.13

    # VWAP
    score += 0.12 if price > vw else -0.12

    # Volume
    if volume_ratio >= 1.5:
        if candles[-1]["close"] > candles[-1]["open"]:
            score += 0.10
        elif candles[-1]["close"] < candles[-1]["open"]:
            score -= 0.10

    # Structure
    if structure["bull_break"]:
        score += 0.15

    if structure["bear_break"]:
        score -= 0.15

    # Rejection
    if structure["lower_wick"] > 0.55:
        score += 0.05

    if structure["upper_wick"] > 0.55:
        score -= 0.05

    score = max(-1, min(1, score))

    return {
        "score": score,
        "price": price,
        "rsi": rv,
        "macd": mh,
        "atr": av,
        "ema20": e20,
        "ema50": e50,
        "ema200": e200,
        "vwap": vw,
        "volume_ratio": volume_ratio,
        "support": structure["support"],
        "resistance": structure["resistance"],
        "bull_break": structure["bull_break"],
        "bear_break": structure["bear_break"],
        "candle_time": candles[-1]["time"]
    }


# =========================================================
# FUNDAMENTAL ANALYSIS
# =========================================================

def fundamental_analysis():
    score = 0.0
    notes = []
    available = 0

    headers = {}

    if CG_KEY:
        headers["x-cg-demo-api-key"] = CG_KEY

    global_data = get_json(
        COINGECKO + "/global",
        headers=headers
    )

    if global_data and "data" in global_data:
        available += 1

        d = global_data["data"]

        change = float(
            d.get("market_cap_change_percentage_24h_usd") or 0
        )

        if change > 1:
            score += 0.30
            notes.append("ارزش کل بازار در حال رشد است")

        elif change < -1:
            score -= 0.30
            notes.append("ارزش کل بازار در حال افت است")

        else:
            notes.append("تغییر ارزش کل بازار محدود است")

    else:
        notes.append("داده CoinGecko ناموجود")

    # Fear and Greed - daily context, not 5m signal
    fg = get_json("https://api.alternative.me/fng/")

    fear_value = None

    if fg and fg.get("data"):
        available += 1
        fear_value = int(fg["data"][0]["value"])

        if fear_value <= 20:
            notes.append("ترس شدید در بازار")

        elif fear_value >= 80:
            notes.append("طمع شدید در بازار")

        else:
            notes.append(f"ترس و طمع: {fear_value}")

    else:
        notes.append("شاخص ترس و طمع ناموجود")

    # News: simple keyword screening, not AI verification
    news = get_json(
        "https://api.gdeltproject.org/api/v2/doc/doc",
        {
            "query": "Bitcoin OR BTC",
            "mode": "ArtList",
            "format": "json",
            "maxrecords": 30,
            "timespan": "24h",
            "sort": "DateDesc"
        },
        timeout=20
    )

    positive_words = [
        "approval", "adoption", "inflow", "surge",
        "bullish", "record high", "positive",
        "institutional buying", "etf inflow"
    ]

    negative_words = [
        "hack", "ban", "lawsuit", "outflow",
        "crash", "bearish", "negative",
        "liquidation", "etf outflow", "fraud"
    ]

    if news and isinstance(news.get("articles"), list):
        available += 1

        positive = 0
        negative = 0

        for article in news["articles"]:
            title = (
                article.get("title") or ""
            ).lower()

            positive += sum(
                1 for word in positive_words if word in title
            )

            negative += sum(
                1 for word in negative_words if word in title
            )

        if positive + negative:
            news_score = (
                positive - negative
            ) / (positive + negative)

            score += max(
                -0.25,
                min(0.25, news_score * 0.25)
            )

        notes.append(
            f"اخبار مثبت: {positive} | منفی: {negative}"
        )

    else:
        notes.append("اطلاعات خبری ناموجود")

    return (
        max(-1, min(1, score)),
        notes,
        fear_value,
        available > 0
    )


# =========================================================
# FUTURES AND PSYCHOLOGY
# =========================================================

def psychology_analysis(state):
    score = 0.0
    notes = []
    available = 0

    funding_data = get_json(
        FUTURES + "/fapi/v1/fundingRate",
        {"symbol": SYMBOL, "limit": 1}
    )

    oi_data = get_json(
        FUTURES + "/fapi/v1/openInterest",
        {"symbol": SYMBOL}
    )

    ratio_data = get_json(
        FUTURES + "/futures/data/takerlongshortRatio",
        {
            "symbol": SYMBOL,
            "period": "5m",
            "limit": 2
        }
    )

    funding = None
    oi = None
    taker_ratio = None

    if funding_data and isinstance(funding_data, list):
        funding = float(funding_data[-1]["fundingRate"])
        available += 1

        if funding > 0.0003:
            score -= 0.20
            notes.append("ازدحام معاملات لانگ")

        elif funding < -0.0003:
            score += 0.20
            notes.append("ازدحام معاملات شورت")

        else:
            notes.append("فاندینگ متعادل")

    else:
        notes.append("Funding ناموجود")

    if oi_data and "openInterest" in oi_data:
        oi = float(oi_data["openInterest"])
        available += 1

        old_oi = state.get("last_oi")
        old_price = state.get("last_price")

        if old_oi and old_price:
            oi_change = (oi - old_oi) / old_oi
            price_change = (
                state["last_price"] - old_price
            ) / old_price

            if oi_change > 0.01 and price_change > 0.002:
                score += 0.15
                notes.append("افزایش قراردادها همراه رشد قیمت")

            elif oi_change > 0.01 and price_change < -0.002:
                score -= 0.15
                notes.append("افزایش قراردادها همراه افت قیمت")

            elif oi_change < -0.01:
                notes.append("کاهش قراردادهای باز")

        else:
            notes.append("در حال ساخت مرجع اولیه Open Interest")

    else:
        notes.append("Open Interest ناموجود")

    if ratio_data and len(ratio_data) > 0:
        taker_ratio = float(
            ratio_data[-1]["buySellRatio"]
        )
        available += 1

        if taker_ratio > 1.15:
            score += 0.15
            notes.append("غلبه خرید تهاجمی")

        elif taker_ratio < 0.87:
            score -= 0.15
            notes.append("غلبه فروش تهاجمی")

        else:
            notes.append("تعادل خرید و فروش")

    else:
        notes.append("نسبت خریدار و فروشنده ناموجود")

    return (
        max(-1, min(1, score)),
        notes,
        oi,
        available > 0
    )


# =========================================================
# FINAL DECISION
# =========================================================

def make_decision(
    technical,
    fundamental,
    psychology,
    fundamental_ok,
    psychology_ok
):
    # Missing core information => no trade
    if not fundamental_ok or not psychology_ok:
        return "NEUTRAL", 0.0

    total_technical = sum(
        technical[tf]["score"] * weight
        for tf, weight in TIMEFRAMES.items()
    )

    total = (
        total_technical * 0.75
        + fundamental * 0.10
        + psychology * 0.15
    )

    tf5 = technical["5m"]["score"]
    tf15 = technical["15m"]["score"]
    tf1h = technical["1h"]["score"]
    tf4h = technical["4h"]["score"]

    # Avoid strong higher-timeframe opposition
    if total >= MIN_SIGNAL and tf5 >= MIN_TF5:
        if tf15 > -0.10 and tf1h > -0.25 and tf4h > -0.35:
            return "BUY", total

    if total <= -MIN_SIGNAL and tf5 <= -MIN_TF5:
        if tf15 < 0.10 and tf1h < 0.25 and tf4h < 0.35:
            return "SELL", total

    return "NEUTRAL", total


# =========================================================
# SIGNAL CONFIRMATION / ANTI FLIP
# =========================================================

def confirm_signal(candidate, candle_time, state):
    now = int(time.time())
    current = state.get("signal", "NEUTRAL")

    if candidate == current:
        state["pending"] = ""
        state["pending_count"] = 0
        state["pending_candle"] = candle_time

        return current, "جهت قبلی همچنان معتبر است"

    if candidate == "NEUTRAL":
        state["pending"] = ""
        state["pending_count"] = 0
        state["pending_candle"] = candle_time

        # Do not erase the confirmed direction merely
        # because one analysis cycle is inconclusive.
        return current, "بازار فعلاً تأیید جدید ندارد"

    # Count only a new closed candle
    if state.get("pending_candle") != candle_time:

        if state.get("pending") == candidate:
            state["pending_count"] = (
                state.get("pending_count", 0) + 1
            )
        else:
            state["pending"] = candidate
            state["pending_count"] = 1

        state["pending_candle"] = candle_time

    if state["pending_count"] < CONFIRM_BARS:
        return current, (
            "منتظر تأیید کندل بسته‌شده دوم هستیم"
        )

    last_change = int(state.get("last_change", 0))

    if current != "NEUTRAL":
        if now - last_change < MIN_SWITCH_SECONDS:
            return current, "فاصله زمانی تغییر جهت کامل نشده"

    state["signal"] = candidate
    state["last_change"] = now
    state["pending"] = ""
    state["pending_count"] = 0

    return candidate, "جهت جدید با دو کندل تأیید شد"


# =========================================================
# REPORT
# =========================================================

def direction(value):
    if value > 0.12:
        return "صعودی"
    if value < -0.12:
        return "نزولی"
    return "خنثی"


def report_text(
    signal,
    total,
    technical,
    fundamental,
    fund_notes,
    psychology,
    psych_notes,
    fear,
    price,
    reason,
    fundamental_ok,
    psychology_ok
):
    labels = {
        "BUY": "🟢 خرید",
        "SELL": "🔴 فروش",
        "NEUTRAL": "⚪ خنثی"
    }

    t5 = technical["5m"]

    text = f"""
🐋 BTC INTELLIGENCE 5M V2
━━━━━━━━━━━━━━━━━━

📌 وضعیت نهایی: {labels[signal]}

💰 قیمت BTC:
{price:,.2f} USDT

📊 امتیاز شواهد:
{total:+.3f}

━━━━━━━━━━━━━━━━━━
📈 تحلیل تکنیکال

5 دقیقه: {direction(technical['5m']['score'])}
15 دقیقه: {direction(technical['15m']['score'])}
1 ساعت: {direction(technical['1h']['score'])}
4 ساعت: {direction(technical['4h']['score'])}

RSI: {t5['rsi']:.2f}
MACD Histogram: {t5['macd']:.4f}
ATR: {t5['atr']:.2f}

EMA20: {t5['ema20']:.2f}
EMA50: {t5['ema50']:.2f}
EMA200: {t5['ema200']:.2f}
VWAP: {t5['vwap']:.2f}

نسبت حجم: {t5['volume_ratio']:.2f}

حمایت: {t5['support']:.2f}
مقاومت: {t5['resistance']:.2f}

━━━━━━━━━━━━━━━━━━
🌍 فاندامنتال

وضعیت داده: {'موجود' if fundamental_ok else 'ناقص'}
امتیاز: {fundamental:+.2f}

{chr(10).join('• ' + x for x in fund_notes)}

━━━━━━━━━━━━━━━━━━
🧠 روان‌شناسی بازار

وضعیت داده: {'موجود' if psychology_ok else 'ناقص'}
امتیاز: {psychology:+.2f}

{chr(10).join('• ' + x for x in psych_notes)}

شاخص ترس و طمع:
{fear if fear is not None else 'ناموجود'}

━━━━━━━━━━━━━━━━━━
🎯 برنامه معامله
"""

    if signal in ("BUY", "SELL"):
        av = t5["atr"]
        risk = max(av * 1.5, price * 0.001)

        if signal == "BUY":
            sl = price - risk
            tp1 = price + risk * 1.5
            tp2 = price + risk * 2
            tp3 = price + risk * 3
        else:
            sl = price + risk
            tp1 = price - risk * 1.5
            tp2 = price - risk * 2
            tp3 = price - risk * 3

        text += f"""
قیمت مرجع: {price:.2f}
حد ضرر اولیه: {sl:.2f}
هدف اول: {tp1:.2f}
هدف دوم: {tp2:.2f}
هدف سوم: {tp3:.2f}

⚠️ قیمت مرجع، تضمین اجرای معامله نیست.
"""

    else:
        text += """
⛔ ورود جدید توصیه نمی‌شود.
داده‌ها یا شرایط بازار برای ورود کافی نیستند.
"""

    text += f"""
━━━━━━━━━━━━━━━━━━
🔒 کنترل سیگنال:
{reason}

⏱ تایم تصمیم: 5 دقیقه
🕒 زمان گزارش:
{datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')}

⚠️ امتیاز، احتمال موفقیت نیست.
⚠️ این ربات سفارش واقعی ثبت نمی‌کند.
"""

    return text


# =========================================================
# MAIN
# =========================================================

def main():
    print("Starting BTC INTELLIGENCE 5M V2")

    if not BOT_TOKEN or not CHAT_ID:
        raise RuntimeError("Telegram credentials missing")

    state, sha = load_state()

    # Fetch each timeframe only once
    candles_by_tf = {}
    technical = {}

    for tf in TIMEFRAMES:
        candles = get_candles(tf)

        if not candles:
            raise RuntimeError(
                f"Missing or incomplete Binance data: {tf}"
            )

        candles_by_tf[tf] = candles
        technical[tf] = analyze_timeframe(candles)

    # Reuse the same 5m candle data
    candle_time = int(
        candles_by_tf["5m"][-1]["time"]
    )

    price = technical["5m"]["price"]

    # Avoid processing the same candle twice
    if state.get("last_processed_candle") == candle_time:
        print("Already processed this closed candle.")
        return

    fundamental, fund_notes, fear, fundamental_ok = (
        fundamental_analysis()
    )

    psychology, psych_notes, oi, psychology_ok = (
        psychology_analysis(state)
    )

    candidate, total = make_decision(
        technical,
        fundamental,
        psychology,
        fundamental_ok,
        psychology_ok
    )

    signal, reason = confirm_signal(
        candidate,
        candle_time,
        state
    )

    # Update OI and price from the same analysis cycle
    if oi is not None:
        state["last_oi"] = oi
        state["last_price"] = price

    state["last_processed_candle"] = candle_time

    now = int(time.time())

    should_send = (
        signal != state.get("last_report_signal", "")
        or now - int(state.get("last_report", 0))
        >= REPORT_INTERVAL
    )

    if should_send:
        message = report_text(
            signal,
            total,
            technical,
            fundamental,
            fund_notes,
            psychology,
            psych_notes,
            fear,
            price,
            reason,
            fundamental_ok,
            psychology_ok
        )

        if telegram(message):
            state["last_report"] = now
            state["last_report_signal"] = signal
        else:
            raise RuntimeError("Telegram report failed")

    save_state(state, sha)

    print(
        "FINAL:", signal,
        "| CANDIDATE:", candidate,
        "| SCORE:", total,
        "| PRICE:", price
    )


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print("MAIN ERROR:", repr(e))
        raise
