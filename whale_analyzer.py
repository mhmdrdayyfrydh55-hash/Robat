
import os
import json
import time
import base64
import requests
from datetime import datetime, timezone

# =========================================================
# BTC INTELLIGENCE 5M V1
# Technical + Fundamental + Market Psychology
# =========================================================

BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")
CG_KEY = os.getenv("COINGECKO_DEMO_API_KEY", "")

GITHUB_TOKEN = os.getenv("GITHUB_TOKEN", "")
GITHUB_REPOSITORY = os.getenv("GITHUB_REPOSITORY", "mhmdrdayyfrydh55-hash/Robat")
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
    "User-Agent": "BTC-INTELLIGENCE-5M/1.0"
}

session = requests.Session()
session.headers.update(HEADERS)


# =========================================================
# HTTP
# =========================================================

def get_json(url, params=None, headers=None, timeout=12):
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
        print(message)
        return False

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
                timeout=15
            )
            r.raise_for_status()
        return True
    except Exception as e:
        print("TELEGRAM ERROR:", e)
        return False


# =========================================================
# PERSISTENT STATE - GITHUB
# =========================================================

def load_state():
    empty = {
        "signal": "NEUTRAL",
        "pending": "",
        "pending_count": 0,
        "pending_candle": 0,
        "last_change": 0,
        "last_report": 0,
        "last_oi": None,
        "last_price": None
    }

    if not GITHUB_TOKEN or not GITHUB_REPOSITORY:
        try:
            with open(STATE_FILE, "r") as f:
                empty.update(json.load(f))
        except Exception:
            pass
        return empty, None

    url = (
        f"https://api.github.com/repos/{GITHUB_REPOSITORY}"
        f"/contents/{STATE_FILE}"
    )

    try:
        r = requests.get(
            url,
            headers={
                "Authorization": f"Bearer {GITHUB_TOKEN}",
                "Accept": "application/vnd.github+json"
            },
            params={"ref": GITHUB_BRANCH},
            timeout=15
        )

        if r.status_code == 200:
            data = r.json()
            content = base64.b64decode(data["content"]).decode()
            empty.update(json.loads(content))
            return empty, data["sha"]

        if r.status_code == 404:
            return empty, None

        print("STATE READ ERROR:", r.status_code)

    except Exception as e:
        print("STATE ERROR:", e)

    return empty, None


def save_state(state, sha):
    content = json.dumps(
        state,
        ensure_ascii=False,
        indent=2
    )

    if not GITHUB_TOKEN or not GITHUB_REPOSITORY:
        with open(STATE_FILE, "w") as f:
            f.write(content)
        return

    url = (
        f"https://api.github.com/repos/{GITHUB_REPOSITORY}"
        f"/contents/{STATE_FILE}"
    )

    payload = {
        "message": "Update BTC Intelligence state",
        "content": base64.b64encode(
            content.encode()
        ).decode(),
        "branch": GITHUB_BRANCH
    }

    if sha:
        payload["sha"] = sha

    try:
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
    except Exception as e:
        print("STATE SAVE ERROR:", e)


# =========================================================
# BINANCE SPOT CANDLES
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

    if not isinstance(data, list) or len(data) < 100:
        return None

    # آخرین کندل ممکن است هنوز بسته نشده باشد.
    data = data[:-1]

    candles = []

    for x in data:
        candles.append({
            "time": int(x[0]),
            "open": float(x[1]),
            "high": float(x[2]),
            "low": float(x[3]),
            "close": float(x[4]),
            "volume": float(x[5]),
            "buy_volume": float(x[9])
        })

    return candles


# =========================================================
# TECHNICAL INDICATORS
# =========================================================

def ema(values, period):
    if len(values) < period:
        return None

    alpha = 2 / (period + 1)
    result = sum(values[:period]) / period

    for value in values[period:]:
        result = value * alpha + result * (1 - alpha)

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


def atr(candles, period=14):
    if len(candles) < period + 1:
        return None

    tr = []

    for i in range(1, len(candles)):
        c = candles[i]
        prev = candles[i - 1]["close"]

        tr.append(max(
            c["high"] - c["low"],
            abs(c["high"] - prev),
            abs(c["low"] - prev)
        ))

    return sum(tr[-period:]) / period


def vwap(candles, period=50):
    subset = candles[-period:]
    total_pv = 0
    total_volume = 0

    for c in subset:
        typical = (
            c["high"] + c["low"] + c["close"]
        ) / 3

        total_pv += typical * c["volume"]
        total_volume += c["volume"]

    if total_volume == 0:
        return None

    return total_pv / total_volume


def macd_histogram(values):
    fast = ema(values, 12)
    slow = ema(values, 26)

    if fast is None or slow is None:
        return 0

    # محاسبه سری MACD برای سیگنال دقیق‌تر
    alpha_fast = 2 / 13
    alpha_slow = 2 / 27

    ef = sum(values[:12]) / 12
    es = sum(values[:26]) / 26

    series = []

    for value in values:
        ef = alpha_fast * value + (1 - alpha_fast) * ef
        es = alpha_slow * value + (1 - alpha_slow) * es
        series.append(ef - es)

    signal = ema(series, 9)

    if signal is None:
        return 0

    return series[-1] - signal


# =========================================================
# CANDLE STRUCTURE
# =========================================================

def candle_structure(candles):
    recent = candles[-21:-1]
    last = candles[-1]

    resistance = max(c["high"] for c in recent)
    support = min(c["low"] for c in recent)

    bullish_break = last["close"] > resistance
    bearish_break = last["close"] < support

    body = last["close"] - last["open"]
    candle_range = max(last["high"] - last["low"], 1e-12)

    body_ratio = abs(body) / candle_range

    upper_wick = (
        last["high"] - max(last["open"], last["close"])
    ) / candle_range

    lower_wick = (
        min(last["open"], last["close"]) - last["low"]
    ) / candle_range

    return {
        "support": support,
        "resistance": resistance,
        "bull_break": bullish_break,
        "bear_break": bearish_break,
        "body_ratio": body_ratio,
        "upper_wick": upper_wick,
        "lower_wick": lower_wick
    }


# =========================================================
# TIMEFRAME ANALYSIS
# =========================================================

def analyze_timeframe(candles):
    if not candles or len(candles) < 100:
        raise ValueError("Insufficient candle data")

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

    if None in (e9, e20, e50, e200, av, vw):
        raise ValueError("Indicator calculation failed")

    avg_volume = sum(volumes[-21:-1]) / 20
    volume_ratio = (
        volumes[-1] / avg_volume if avg_volume > 0 else 0
    )

    structure = candle_structure(candles)

    score = 0.0

    # EMA trend
    if e9 > e20:
        score += 0.18
    else:
        score -= 0.18

    if e20 > e50:
        score += 0.18
    else:
        score -= 0.18

    if price > e200:
        score += 0.14
    else:
        score -= 0.14

    # RSI momentum
    if 52 <= rv <= 70:
        score += 0.13
    elif 30 <= rv < 48:
        score -= 0.13
    elif rv > 75:
        score -= 0.04
    elif rv < 25:
        score += 0.04

    # MACD
    if mh > 0:
        score += 0.13
    else:
        score -= 0.13

    # VWAP
    if price > vw:
        score += 0.12
    else:
        score -= 0.12

    # Volume confirmation
    if volume_ratio >= 1.5:
        if closes[-1] > candles[-1]["open"]:
            score += 0.10
        else:
            score -= 0.10

    # Market structure
    if structure["bull_break"]:
        score += 0.15

    if structure["bear_break"]:
        score -= 0.15

    # Rejection wicks
    if structure["lower_wick"] > 0.55:
        score += 0.05

    if structure["upper_wick"] > 0.55:
        score -= 0.05

    score = max(-1, min(1, score))

    return {
        "score": score,
        "price": price,
        "rsi": rv,
        "atr": av,
        "ema20": e20,
        "ema50": e50,
        "ema200": e200,
        "vwap": vw,
        "volume_ratio": volume_ratio,
        "support": structure["support"],
        "resistance": structure["resistance"],
        "bull_break": structure["bull_break"],
        "bear_break": structure["bear_break"]
    }


# =========================================================
# FUNDAMENTAL ANALYSIS
# =========================================================

def fundamental_analysis():
    score = 0.0
    notes = []

    # CoinGecko market information
    headers = {}

    if CG_KEY:
        headers["x-cg-demo-api-key"] = CG_KEY

    global_data = get_json(
        COINGECKO + "/global",
        headers=headers
    )

    if global_data and "data" in global_data:
        d = global_data["data"]

        market_change = float(
            d.get("market_cap_change_percentage_24h_usd") or 0
        )

        if market_change > 1:
            score += 0.30
            notes.append("رشد ارزش کل بازار")

        elif market_change < -1:
            score -= 0.30
            notes.append("افت ارزش کل بازار")

        else:
            notes.append("ارزش کل بازار تقریباً خنثی")

    else:
        notes.append("اطلاعات CoinGecko در دسترس نیست")

    # Fear and Greed
    fg = get_json("https://api.alternative.me/fng/")

    fear_value = None

    if fg and fg.get("data"):
        fear_value = int(fg["data"][0]["value"])

        if fear_value <= 20:
            score += 0.12
            notes.append("ترس شدید؛ احتمال فشار فروش اشباع")

        elif fear_value >= 80:
            score -= 0.12
            notes.append("طمع شدید؛ احتمال خرید هیجانی")

        else:
            notes.append(f"ترس و طمع: {fear_value}")

    else:
        notes.append("شاخص ترس و طمع ناموجود")

    # GDELT News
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

    positive = 0
    negative = 0

    if news and isinstance(news.get("articles"), list):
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

        if positive + negative > 0:
            news_score = (
                positive - negative
            ) / (positive + negative)

            score += max(-0.25, min(0.25, news_score * 0.25))

        notes.append(
            f"اخبار مثبت: {positive} | منفی: {negative}"
        )
    else:
        notes.append("داده خبری در دسترس نیست")

    return max(-1, min(1, score)), notes, fear_value


# =========================================================
# FUTURES AND MARKET PSYCHOLOGY
# =========================================================

def psychology_analysis(state):
    score = 0.0
    notes = []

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

    if funding_data:
        funding = float(funding_data[-1]["fundingRate"])

        if funding > 0.0003:
            score -= 0.20
            notes.append("ازدحام معاملات لانگ")

        elif funding < -0.0003:
            score += 0.20
            notes.append("ازدحام معاملات شورت")

        else:
            notes.append("فاندینگ متعادل")

    else:
        notes.append("فاندینگ در دسترس نیست")

    if oi_data:
        oi = float(oi_data["openInterest"])

        old_oi = state.get("last_oi")
        old_price = state.get("last_price")

        # OI به‌تنهایی جهت بازار را مشخص نمی‌کند.
        if old_oi and old_price:
            oi_change = (oi - old_oi) / old_oi
            price = state.get("last_price")

            if oi_change > 0.015 and price:
                notes.append("افزایش قابل توجه Open Interest")

            elif oi_change < -0.015:
                notes.append("کاهش قابل توجه Open Interest")

    else:
        notes.append("Open Interest در دسترس نیست")

    if ratio_data:
        taker_ratio = float(
            ratio_data[-1]["buySellRatio"]
        )

        if taker_ratio > 1.15:
            score += 0.15
            notes.append("قدرت خرید تهاجمی بیشتر است")

        elif taker_ratio < 0.87:
            score -= 0.15
            notes.append("قدرت فروش تهاجمی بیشتر است")

        else:
            notes.append("فشار خرید و فروش متعادل")

    else:
        notes.append("نسبت خریدار و فروشنده ناموجود")

    # تغییر OI همراه با تغییر قیمت
    if oi is not None:
        old_oi = state.get("last_oi")
        old_price = state.get("last_price")

        if old_oi and old_price and old_price > 0:
            oi_change = (oi - old_oi) / old_oi
            price_change = (
                state["last_price"] - old_price
            ) / old_price

            if oi_change > 0.01 and price_change > 0.002:
                score += 0.15
                notes.append("رشد قیمت همراه با ورود قراردادها")

            elif oi_change > 0.01 and price_change < -0.002:
                score -= 0.15
                notes.append("افت قیمت همراه با افزایش قراردادها")

            elif oi_change < -0.01:
                notes.append("کاهش قراردادهای باز")

    return max(-1, min(1, score)), notes, oi


# =========================================================
# FINAL DECISION
# =========================================================

def make_decision(technical, fundamental, psychology):
    total = sum(
        technical[tf]["score"] * weight
        for tf, weight in TIMEFRAMES.items()
    )

    # فاندامنتال و روان‌شناسی نقش فیلتر دارند.
    total = (
        total * 0.75
        + fundamental * 0.10
        + psychology * 0.15
    )

    tf5 = technical["5m"]["score"]
    tf15 = technical["15m"]["score"]
    tf1h = technical["1h"]["score"]
    tf4h = technical["4h"]["score"]

    if total >= MIN_SIGNAL and tf5 >= MIN_TF5:
        if tf15 > -0.10 and tf1h > -0.25 and tf4h > -0.35:
            return "BUY", total

    if total <= -MIN_SIGNAL and tf5 <= -MIN_TF5:
        if tf15 < 0.10 and tf1h < 0.25 and tf4h < 0.35:
            return "SELL", total

    return "NEUTRAL", total


# =========================================================
# SIGNAL CONFIRMATION AND ANTI-FLIP
# =========================================================

def confirm_signal(candidate, candle_time, state):
    now = int(time.time())

    current = state.get("signal", "NEUTRAL")

    if candidate == current:
        state["pending"] = ""
        state["pending_count"] = 0
        state["pending_candle"] = candle_time
        return current, "سیگنال قبلی همچنان معتبر است"

    if candidate == "NEUTRAL":
        state["pending"] = ""
        state["pending_count"] = 0
        state["pending_candle"] = candle_time
        state["signal"] = "NEUTRAL"
        state["last_change"] = now

        return "NEUTRAL", "شرایط ورود تأیید نشد"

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
        return "NEUTRAL", (
            "در انتظار تأیید کندل دوم؛ "
            "هنوز سیگنال قطعی صادر نمی‌شود"
        )

    last_change = int(state.get("last_change", 0))

    if current != "NEUTRAL":
        if now - last_change < MIN_SWITCH_SECONDS:
            return "NEUTRAL", (
                "تغییر جهت هنوز تأیید زمانی نشده است"
            )

    state["signal"] = candidate
    state["last_change"] = now
    state["pending"] = ""
    state["pending_count"] = 0

    return candidate, "جهت جدید تأیید شد"


# =========================================================
# REPORT
# =========================================================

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
    reason
):
    labels = {
        "BUY": "🟢 خرید",
        "SELL": "🔴 فروش",
        "NEUTRAL": "⚪ خنثی"
    }

    def direction(value):
        if value > 0.12:
            return "صعودی"
        if value < -0.12:
            return "نزولی"
        return "خنثی"

    t5 = technical["5m"]

    text = f"""
🐋 BTC INTELLIGENCE 5M V1
━━━━━━━━━━━━━━━━━━

📌 وضعیت نهایی: {labels[signal]}

💰 قیمت بیت‌کوین:
{price:,.2f} USDT

📊 قدرت شواهد:
{total:+.3f}

━━━━━━━━━━━━━━━━━━
📈 تحلیل تکنیکال

5 دقیقه: {direction(technical['5m']['score'])}
15 دقیقه: {direction(technical['15m']['score'])}
1 ساعت: {direction(technical['1h']['score'])}
4 ساعت: {direction(technical['4h']['score'])}

RSI: {t5['rsi']:.2f}
ATR: {t5['atr']:.2f}
EMA20: {t5['ema20']:.2f}
EMA50: {t5['ema50']:.2f}
EMA200: {t5['ema200']:.2f}
VWAP: {t5['vwap']:.2f}

نسبت حجم: {t5['volume_ratio']:.2f}

حمایت نزدیک: {t5['support']:.2f}
مقاومت نزدیک: {t5['resistance']:.2f}

━━━━━━━━━━━━━━━━━━
🌍 تحلیل فاندامنتال

امتیاز: {fundamental:+.2f}

{chr(10).join('• ' + x for x in fund_notes)}

━━━━━━━━━━━━━━━━━━
🧠 روان‌شناسی بازار

امتیاز: {psychology:+.2f}

{chr(10).join('• ' + x for x in psych_notes)}

شاخص ترس و طمع: {fear if fear is not None else 'ناموجود'}

━━━━━━━━━━━━━━━━━━
🎯 برنامه معامله
"""

    if signal in ("BUY", "SELL"):
        av = t5["atr"]
        risk = max(av * 1.5, price * 0.001)

        if signal == "BUY":
            sl = price - risk
            tp1 = price + risk * 1.5
            tp2 = price + risk * 2.0
            tp3 = price + risk * 3.0
        else:
            sl = price + risk
            tp1 = price - risk * 1.5
            tp2 = price - risk * 2.0
            tp3 = price - risk * 3.0

        text += f"""
ورود مرجع: {price:.2f}
حد ضرر اولیه: {sl:.2f}
هدف اول: {tp1:.2f}
هدف دوم: {tp2:.2f}
هدف سوم: {tp3:.2f}

⚠️ ورود باید با کنترل اسپرد و اجرای واقعی انجام شود.
"""
    else:
        text += """
⛔ فعلاً ورود نکن.
بازار شرایط کافی برای خرید یا فروش ندارد.
"""

    text += f"""
━━━━━━━━━━━━━━━━━━
🔒 کنترل سیگنال:
{reason}

⏱ تایم تصمیم: 5 دقیقه
🕒 زمان گزارش: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}

⚠️ امتیازها احتمال موفقیت نیستند.
⚠️ تحلیل تضمین سود نیست.
"""

    return text


# =========================================================
# MAIN
# =========================================================

def main():
    print("Starting BTC INTELLIGENCE 5M...")

    if not BOT_TOKEN or not CHAT_ID:
        raise RuntimeError("Telegram credentials are missing")

    state, sha = load_state()

    technical = {}

    for tf in TIMEFRAMES:
        candles = get_candles(tf)

        if not candles:
            raise RuntimeError(
                f"Missing or incomplete Binance data: {tf}"
            )

        technical[tf] = analyze_timeframe(candles)

    price = technical["5m"]["price"]

    # زمان آخرین کندل بسته شده 5 دقیقه
    candle_time = int(
        get_candles("5m")[-1]["time"]
    )

    fundamental, fund_notes, fear = fundamental_analysis()

    psychology, psych_notes, oi = psychology_analysis(state)

    candidate, total = make_decision(
        technical,
        fundamental,
        psychology
    )

    signal, reason = confirm_signal(
        candidate,
        candle_time,
        state
    )

    # به‌روزرسانی داده‌های مرجع OI و قیمت
    if oi is not None:
        state["last_oi"] = oi

    state["last_price"] = price

    now = int(time.time())

    # فقط تغییر سیگنال یا گزارش دوره‌ای ارسال شود.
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
            reason
        )

        if telegram(message):
            state["last_report"] = now
            state["last_report_signal"] = signal

    save_state(state, sha)

    print(
        "FINAL:",
        signal,
        "SCORE:",
        total,
        "CANDIDATE:",
        candidate
    )


if __name__ == "__main__":
    main()
