
import os
import time
import requests
from datetime import datetime, timezone

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

# ==========================================
# SETTINGS
# ==========================================

BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")
KOTE_API_KEY = os.getenv("KOTE_API_KEY", "")

BASE_URL = "https://data-api.binance.vision"
SYMBOL = "BTCUSDT"

TIMEFRAMES = {
    "5m":  ("۵ دقیقه", "۱ ساعت", 12),
    "15m": ("۱۵ دقیقه", "۲ ساعت", 8),
    "30m": ("۳۰ دقیقه", "۳ ساعت", 6),
    "1h":  ("۱ ساعته", "۱۲ ساعت", 12),
    "4h":  ("۴ ساعته", "۲۴ ساعت", 6),
    "1d":  ("روزانه", "۷ روز", 7),
}

session = requests.Session()
session.headers.update({"User-Agent": "BTC-Whale-Analyzer/2.0"})


# ==========================================
# DATA
# ==========================================

def fetch_klines(interval, limit=250):
    url = f"{BASE_URL}/api/v3/klines"

    try:
        r = session.get(
            url,
            params={
                "symbol": SYMBOL,
                "interval": interval,
                "limit": limit
            },
            timeout=20
        )
        r.raise_for_status()
        raw = r.json()

        now_ms = int(time.time() * 1000)
        candles = []

        for x in raw:
            # فقط کندل بسته شده
            if int(x[6]) >= now_ms:
                continue

            candles.append({
                "open": float(x[1]),
                "high": float(x[2]),
                "low": float(x[3]),
                "close": float(x[4]),
                "volume": float(x[5]),
                "trades": int(x[8]),
                "buy_volume": float(x[9]),
                "time": int(x[0])
            })

        if len(candles) < 60:
            raise ValueError("Not enough closed candles")

        return candles

    except Exception as e:
        print(f"Data error {interval}: {e}")
        return None


# ==========================================
# INDICATORS
# ==========================================

def ema(values, period):
    if len(values) < period:
        return None

    alpha = 2 / (period + 1)
    result = sum(values[:period]) / period

    for value in values[period:]:
        result = value * alpha + result * (1 - alpha)

    return result


def rsi(values, period=14):
    if len(values) < period + 1:
        return 50.0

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
        return 100.0 if avg_gain else 50.0

    rs = avg_gain / avg_loss
    return 100 - (100 / (1 + rs))


def macd(values):
    if len(values) < 35:
        return 0, 0, 0

    fast = ema(values[-100:], 12)
    slow = ema(values[-100:], 26)

    if fast is None or slow is None:
        return 0, 0, 0

    # محاسبه سری MACD برای سیگنال
    fast_series = []
    slow_series = []

    for i in range(26, len(values) + 1):
        segment = values[:i]
        fast_series.append(ema(segment[-100:], 12))
        slow_series.append(ema(segment[-100:], 26))

    line = [
        a - b for a, b in zip(fast_series, slow_series)
        if a is not None and b is not None
    ]

    if len(line) < 9:
        return fast - slow, 0, 0

    signal = ema(line, 9)
    current = line[-1]

    return current, signal, current - signal


def atr(candles, period=14):
    if len(candles) < period + 1:
        return 0

    trs = []

    for i in range(1, len(candles)):
        c = candles[i]
        prev = candles[i - 1]["close"]

        tr = max(
            c["high"] - c["low"],
            abs(c["high"] - prev),
            abs(c["low"] - prev)
        )
        trs.append(tr)

    value = sum(trs[:period]) / period

    for tr in trs[period:]:
        value = (value * (period - 1) + tr) / period

    return value


# ==========================================
# ANALYSIS
# ==========================================

def analyze(candles, tf):
    if not candles:
        return None

    closes = [c["close"] for c in candles]
    volumes = [c["volume"] for c in candles]

    price = closes[-1]

    e20 = ema(closes, 20)
    e50 = ema(closes, 50)
    e200 = ema(closes, 200)

    rv = rsi(closes)
    m_line, m_signal, m_hist = macd(closes)
    av = atr(candles)

    recent_count = TIMEFRAMES[tf][2]
    old_price = closes[-recent_count - 1]
    change = (price / old_price - 1) * 100

    avg_volume = sum(volumes[-21:-1]) / 20
    volume_ratio = (
        volumes[-1] / avg_volume if avg_volume else 0
    )

    candle = candles[-1]
    buy_volume = candle["buy_volume"]
    sell_volume = max(candle["volume"] - buy_volume, 0)

    buy_ratio = (
        buy_volume / candle["volume"]
        if candle["volume"] else 0.5
    )

    bull = 0
    bear = 0
    signals = []

    # Trend
    if price > e20 > e50:
        bull += 2
        signals.append("روند کوتاه‌مدت صعودی")
    elif price < e20 < e50:
        bear += 2
        signals.append("روند کوتاه‌مدت نزولی")

    if e50 > e200:
        bull += 2
        signals.append("ساختار میان‌مدت صعودی")
    elif e50 < e200:
        bear += 2
        signals.append("ساختار میان‌مدت نزولی")

    # RSI
    if rv < 30:
        bull += 1
        signals.append("RSI در اشباع فروش")
    elif rv > 70:
        bear += 1
        signals.append("RSI در اشباع خرید")

    # MACD
    if m_hist > 0 and m_line > m_signal:
        bull += 2
        signals.append("مومنتوم MACD مثبت")
    elif m_hist < 0 and m_line < m_signal:
        bear += 2
        signals.append("مومنتوم MACD منفی")

    # Volume
    if volume_ratio >= 2:
        if buy_ratio > 0.55:
            bull += 2
            signals.append("حجم غیرعادی با غلبه خرید تهاجمی")
        elif buy_ratio < 0.45:
            bear += 2
            signals.append("حجم غیرعادی با غلبه فروش تهاجمی")
        else:
            signals.append("حجم غیرعادی بدون برتری مشخص")

    # Taker buy/sell
    if buy_ratio > 0.60:
        bull += 1
        signals.append("فشار خرید بیشتر")
    elif buy_ratio < 0.40:
        bear += 1
        signals.append("فشار فروش بیشتر")

    # Recent price action
    if change > 1:
        bull += 1
        signals.append("حرکت مثبت قیمت")
    elif change < -1:
        bear += 1
        signals.append("حرکت منفی قیمت")

    # Support / Resistance
    recent = candles[-50:]
    support = min(c["low"] for c in recent)
    resistance = max(c["high"] for c in recent)

    # Verdict
    diff = bull - bear

    if diff >= 6:
        verdict = "🟢 صعودی قوی"
    elif diff >= 3:
        verdict = "🟢 صعودی"
    elif diff >= 1:
        verdict = "🟢 تمایل صعودی"
    elif diff <= -6:
        verdict = "🔴 نزولی قوی"
    elif diff <= -3:
        verdict = "🔴 نزولی"
    elif diff <= -1:
        verdict = "🔴 تمایل نزولی"
    else:
        verdict = "⚪ خنثی"

    return {
        "price": price,
        "change": change,
        "rsi": rv,
        "ema20": e20,
        "ema50": e50,
        "ema200": e200,
        "macd": m_hist,
        "atr": av,
        "volume_ratio": volume_ratio,
        "buy_ratio": buy_ratio,
        "support": support,
        "resistance": resistance,
        "bull": bull,
        "bear": bear,
        "verdict": verdict,
        "signals": signals
    }


# ==========================================
# OPTIONAL NETFLOW
# ==========================================

def get_netflow():
    if not KOTE_API_KEY:
        return None

    try:
        from kotecharts import KoteCharts

        raw = KoteCharts(
            api_key=KOTE_API_KEY
        ).latest("exchange-netflow")

        if isinstance(raw, (int, float)):
            return float(raw)

        if isinstance(raw, dict):
            for key in ("exNetBtc", "netflow", "value"):
                if isinstance(raw.get(key), (int, float)):
                    return float(raw[key])

    except Exception as e:
        print("Netflow error:", e)

    return None


# ==========================================
# REPORT
# ==========================================

def build_report():
    results = {}

    for tf, (label, recent_label, _) in TIMEFRAMES.items():
        candles = fetch_klines(tf)

        if candles:
            result = analyze(candles, tf)
            if result:
                results[tf] = result

        time.sleep(0.25)

    if not results:
        return "❌ دریافت اطلاعات بازار ناموفق بود."

    lines = [
        "🐋 <b>BTC WHALE ANALYZER V2</b>",
        f"⏰ {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}",
        "━━━━━━━━━━━━━━━━━━",
        f"💰 قیمت BTC: <b>${results.get('5m', next(iter(results.values())))['price']:,.2f}</b>",
        ""
    ]

    total_bull = 0
    total_bear = 0

    for tf, (label, recent_label, _) in TIMEFRAMES.items():
        if tf not in results:
            lines.append(f"⚠️ {label}: داده موجود نیست")
            continue

        r = results[tf]
        total_bull += r["bull"]
        total_bear += r["bear"]

        lines.extend([
            f"━━ <b>{label}</b> ━━",
            f"نتیجه: {r['verdict']}",
            f"RSI: {r['rsi']:.1f}",
            f"تغییر {recent_label}: {r['change']:+.2f}%",
            f"EMA20: {r['ema20']:,.2f}",
            f"EMA50: {r['ema50']:,.2f}",
            f"EMA200: {r['ema200']:,.2f}",
            f"MACD Histogram: {r['macd']:.2f}",
            f"ATR: {r['atr']:.2f}",
            f"نسبت حجم: {r['volume_ratio']:.2f}x",
            f"فشار خرید: {r['buy_ratio']*100:.1f}%",
            f"حمایت: ${r['support']:,.2f}",
            f"مقاومت: ${r['resistance']:,.2f}",
            "نشانه‌ها:"
        ])

        for signal in r["signals"]:
            lines.append(f"• {signal}")

        lines.append("")

    # Overall
    diff = total_bull - total_bear

    if diff >= 8:
        overall = "🟢🟢 تمایل صعودی قوی"
    elif diff >= 3:
        overall = "🟢 تمایل صعودی"
    elif diff <= -8:
        overall = "🔴🔴 تمایل نزولی قوی"
    elif diff <= -3:
        overall = "🔴 تمایل نزولی"
    else:
        overall = "⚪ بازار ترکیبی / خنثی"

    lines.extend([
        "━━━━━━━━━━━━━━━━━━",
        "<b>📊 جمع‌بندی چندتایم‌فریمی</b>",
        f"نتیجه: {overall}",
        f"امتیاز صعودی: {total_bull}",
        f"امتیاز نزولی: {total_bear}",
        ""
    ])

    # Netflow is reported separately.
    nf = get_netflow()

    if nf is not None:
        direction = "خروج از صرافی‌ها" if nf < 0 else "ورود به صرافی‌ها"
        lines.extend([
            "🐋 <b>جریان سرمایه صرافی‌ها</b>",
            f"Netflow: {nf:,.2f} BTC",
            f"جهت: {direction}",
            "⚠️ این داده به‌تنهایی اثبات خرید یا فروش نهنگ‌ها نیست."
        ])
    else:
        lines.append("🐋 Netflow: اطلاعات در دسترس نیست.")

    lines.extend([
        "",
        "⚠️ این گزارش تحلیل تکنیکال است، نه تضمین جهت قیمت.",
        "حجم خرید تهاجمی معادل شناسایی قطعی نهنگ نیست."
    ])

    return "\n".join(lines)


# ==========================================
# TELEGRAM
# ==========================================

def send_telegram(message):
    if not BOT_TOKEN or not CHAT_ID:
        print("❌ TELEGRAM_BOT_TOKEN یا TELEGRAM_CHAT_ID تنظیم نشده.")
        print(message)
        return

    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"

    # Telegram message limit
    chunks = []
    current = ""

    for line in message.split("\n"):
        if len(current) + len(line) + 1 > 3900:
            chunks.append(current)
            current = ""

        current += line + "\n"

    if current:
        chunks.append(current)

    for chunk in chunks:
        try:
            r = session.post(
                url,
                json={
                    "chat_id": CHAT_ID,
                    "text": chunk,
                    "parse_mode": "HTML"
                },
                timeout=20
            )

            r.raise_for_status()

            if not r.json().get("ok"):
                print("Telegram rejected message:", r.text)

        except Exception as e:
            print("Telegram error:", e)
            return

    print("✅ Report sent.")


# ==========================================
# MAIN
# ==========================================

if __name__ == "__main__":
    print("Starting BTC Whale Analyzer V2...")

    report = build_report()

    print(report)

    send_telegram(report)
