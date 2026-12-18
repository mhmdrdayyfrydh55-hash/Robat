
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
# CONFIG
# ==========================================

BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")
CG_KEY = os.getenv("COINGECKO_DEMO_API_KEY", "")
KOTE_KEY = os.getenv("KOTE_API_KEY", "")

SYMBOL = "BTCUSDT"
BINANCE = "https://data-api.binance.vision"
COINGECKO = "https://api.coingecko.com/api/v3"

TIMEFRAMES = {
    "5m": "۵ دقیقه",
    "15m": "۱۵ دقیقه",
    "30m": "۳۰ دقیقه",
    "1h": "۱ ساعته",
    "4h": "۴ ساعته",
    "1d": "روزانه"
}

session = requests.Session()
session.headers.update({"User-Agent": "BTC-Whale-Analyzer/4.0"})


# ==========================================
# HTTP
# ==========================================

def get_json(url, params=None, headers=None):
    response = session.get(
        url, params=params, headers=headers, timeout=25
    )
    response.raise_for_status()
    return response.json()


# ==========================================
# BINANCE REAL CANDLES
# ==========================================

def get_klines(interval):
    data = get_json(
        BINANCE + "/api/v3/klines",
        {
            "symbol": SYMBOL,
            "interval": interval,
            "limit": 250
        }
    )

    now = int(time.time() * 1000)
    candles = []

    for x in data:
        if int(x[6]) >= now:
            continue

        candles.append({
            "time": int(x[0]),
            "open": float(x[1]),
            "high": float(x[2]),
            "low": float(x[3]),
            "close": float(x[4]),
            "volume": float(x[5]),
            "trades": int(x[8]),
            "buy_volume": float(x[9]),
            "quote_volume": float(x[7])
        })

    if len(candles) < 205:
        raise ValueError(f"کندل کافی نیست: {interval}")

    return candles


# ==========================================
# INDICATORS
# ==========================================

def ema(values, period):
    if len(values) < period:
        return None

    value = sum(values[:period]) / period
    alpha = 2 / (period + 1)

    for x in values[period:]:
        value = x * alpha + value * (1 - alpha)

    return value


def rsi(values, period=14):
    if len(values) < period + 1:
        return None

    changes = [
        values[i] - values[i-1]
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
        return 100 if avg_gain else 50

    return 100 - 100 / (1 + avg_gain / avg_loss)


def macd(values):
    if len(values) < 60:
        return None, None, None

    line = []

    for i in range(35, len(values) + 1):
        segment = values[:i]
        fast = ema(segment, 12)
        slow = ema(segment, 26)
        line.append(fast - slow)

    signal = ema(line, 9)
    current = line[-1]

    return current, signal, current - signal


def calculate_atr(candles, period=14):
    trs = []

    for i in range(1, len(candles)):
        c = candles[i]
        prev = candles[i-1]["close"]

        trs.append(max(
            c["high"] - c["low"],
            abs(c["high"] - prev),
            abs(c["low"] - prev)
        ))

    if len(trs) < period:
        return None

    value = sum(trs[:period]) / period

    for tr in trs[period:]:
        value = (value * (period-1) + tr) / period

    return value


# ==========================================
# TECHNICAL ANALYSIS
# ==========================================

def analyze(candles):
    closes = [c["close"] for c in candles]
    volumes = [c["volume"] for c in candles]

    price = closes[-1]

    e20 = ema(closes, 20)
    e50 = ema(closes, 50)
    e200 = ema(closes, 200)

    rv = rsi(closes)
    m_line, m_signal, m_hist = macd(closes)
    av = calculate_atr(candles)

    avg_volume = sum(volumes[-21:-1]) / 20
    volume_ratio = (
        volumes[-1] / avg_volume if avg_volume else 0
    )

    candle = candles[-1]

    buy_ratio = (
        candle["buy_volume"] / candle["volume"]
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
        signals.append("اشباع فروش RSI")
    elif rv > 70:
        signals.append("اشباع خرید RSI")

    # MACD
    if m_hist > 0:
        bull += 2
        signals.append("مومنتوم مثبت MACD")
    else:
        bear += 2
        signals.append("مومنتوم منفی MACD")

    # Volume and aggressive orders
    if volume_ratio >= 2:
        if buy_ratio >= 0.60:
            bull += 2
            signals.append("حجم غیرعادی با غلبه خرید تهاجمی")
        elif buy_ratio <= 0.40:
            bear += 2
            signals.append("حجم غیرعادی با غلبه فروش تهاجمی")
        else:
            signals.append("حجم غیرعادی بدون برتری روشن")

    if buy_ratio >= 0.58:
        bull += 1
        signals.append("فشار خرید بیشتر")
    elif buy_ratio <= 0.42:
        bear += 1
        signals.append("فشار فروش بیشتر")

    # Price change
    change = (
        (closes[-1] / closes[-13] - 1) * 100
    )

    if change > 1:
        bull += 1
    elif change < -1:
        bear += 1

    # Support / Resistance
    recent = candles[-50:]
    support = min(c["low"] for c in recent)
    resistance = max(c["high"] for c in recent)

    diff = bull - bear

    if diff >= 6:
        verdict = "🟢 صعودی قوی"
    elif diff >= 3:
        verdict = "🟢 تمایل صعودی"
    elif diff <= -6:
        verdict = "🔴 نزولی قوی"
    elif diff <= -3:
        verdict = "🔴 تمایل نزولی"
    else:
        verdict = "⚪ خنثی"

    return {
        "price": price,
        "rsi": rv,
        "ema20": e20,
        "ema50": e50,
        "ema200": e200,
        "macd": m_hist,
        "atr": av,
        "volume_ratio": volume_ratio,
        "buy_ratio": buy_ratio,
        "change": change,
        "support": support,
        "resistance": resistance,
        "bull": bull,
        "bear": bear,
        "verdict": verdict,
        "signals": signals
    }


# ==========================================
# LARGE TRADES
# ==========================================

def analyze_large_trades():
    trades = get_json(
        BINANCE + "/api/v3/aggTrades",
        {"symbol": SYMBOL, "limit": 1000}
    )

    buy_usd = 0
    sell_usd = 0
    large_buy = 0
    large_sell = 0
    largest = 0

    # Threshold: 100,000 USDT per aggregated trade
    threshold = 100_000

    for trade in trades:
        price = float(trade["p"])
        qty = float(trade["q"])
        value = price * qty

        # m=True means buyer was maker:
        # aggressive taker was the seller.
        if trade["m"]:
            sell_usd += value
            if value >= threshold:
                large_sell += value
        else:
            buy_usd += value
            if value >= threshold:
                large_buy += value

        largest = max(largest, value)

    return {
        "buy": buy_usd,
        "sell": sell_usd,
        "large_buy": large_buy,
        "large_sell": large_sell,
        "largest": largest,
        "count": len(trades)
    }


# ==========================================
# COINGECKO MARKET CONTEXT
# ==========================================

def coingecko_data():
    if not CG_KEY:
        raise ValueError("کلید CoinGecko تنظیم نشده")

    headers = {"x-cg-demo-api-key": CG_KEY}

    market = get_json(
        COINGECKO + "/coins/markets",
        {
            "vs_currency": "usd",
            "ids": "bitcoin",
            "price_change_percentage": "24h,7d"
        },
        headers
    )[0]

    tickers = get_json(
        COINGECKO + "/coins/bitcoin/tickers",
        {"order": "volume_desc", "page": 1},
        headers
    ).get("tickers", [])

    exchange_volumes = {}

    for ticker in tickers:
        name = (ticker.get("market") or {}).get(
            "name", "Unknown"
        )

        converted = ticker.get("converted_volume") or {}
        volume = converted.get("usd")

        if volume is None:
            continue

        exchange_volumes[name] = (
            exchange_volumes.get(name, 0) + float(volume)
        )

    ranked = sorted(
        exchange_volumes.items(),
        key=lambda x: x[1],
        reverse=True
    )[:5]

    return market, ranked


# ==========================================
# OPTIONAL NETFLOW
# ==========================================

def get_netflow():
    if not KOTE_KEY:
        return None

    try:
        from kotecharts import KoteCharts

        raw = KoteCharts(api_key=KOTE_KEY).latest(
            "exchange-netflow"
        )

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

    for tf, label in TIMEFRAMES.items():
        candles = get_klines(tf)
        results[tf] = analyze(candles)
        time.sleep(0.25)

    market, exchanges = coingecko_data()
    whale = analyze_large_trades()
    netflow = get_netflow()

    total_bull = sum(r["bull"] for r in results.values())
    total_bear = sum(r["bear"] for r in results.values())

    diff = total_bull - total_bear

    if diff >= 10:
        overall = "🟢 صعودی قوی"
    elif diff >= 4:
        overall = "🟢 متمایل به صعود"
    elif diff <= -10:
        overall = "🔴 نزولی قوی"
    elif diff <= -4:
        overall = "🔴 متمایل به نزول"
    else:
        overall = "⚪ خنثی / چندگانه"

    lines = [
        "🐋 <b>BTC WHALE ANALYZER V4</b>",
        datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "━━━━━━━━━━━━━━━━━━",
        f"💰 Binance BTC: ${results['5m']['price']:,.2f}",
        f"🌐 CoinGecko BTC: ${market['current_price']:,.2f}",
        f"📊 اختلاف دو منبع: "
        f"{(market['current_price']/results['5m']['price']-1)*100:+.3f}%",
        f"تغییر ۲۴ ساعت CoinGecko: "
        f"{market.get('price_change_percentage_24h') or 0:+.2f}%",
        f"حجم کل ۲۴ ساعت: ${market['total_volume']:,.0f}",
        ""
    ]

    for tf, label in TIMEFRAMES.items():
        r = results[tf]

        lines.extend([
            f"━━ <b>{label}</b> ━━",
            f"جهت: {r['verdict']}",
            f"RSI: {r['rsi']:.1f}",
            f"تغییر اخیر: {r['change']:+.2f}%",
            f"EMA20: {r['ema20']:,.2f}",
            f"EMA50: {r['ema50']:,.2f}",
            f"EMA200: {r['ema200']:,.2f}",
            f"MACD: {r['macd']:.2f}",
            f"ATR: {r['atr']:.2f}",
            f"نسبت حجم: {r['volume_ratio']:.2f}x",
            f"خرید تهاجمی: {r['buy_ratio']*100:.1f}%",
            f"حمایت: ${r['support']:,.2f}",
            f"مقاومت: ${r['resistance']:,.2f}",
            "نشانه‌ها:"
        ])

        for signal in r["signals"]:
            lines.append("• " + signal)

        lines.append("")

    lines.extend([
        "━━━━━━━━━━━━━━━━━━",
        "🐋 <b>تحلیل معاملات بزرگ Binance</b>",
        f"تعداد معاملات بررسی‌شده: {whale['count']}",
        f"خرید تهاجمی: ${whale['buy']:,.0f}",
        f"فروش تهاجمی: ${whale['sell']:,.0f}",
        f"خریدهای بزرگ بالای 100K: ${whale['large_buy']:,.0f}",
        f"فروش‌های بزرگ بالای 100K: ${whale['large_sell']:,.0f}",
        f"بزرگ‌ترین معامله تجمیعی: ${whale['largest']:,.0f}",
        "⚠️ معامله بزرگ به‌تنهایی هویت نهنگ را ثابت نمی‌کند.",
        "",
        "🏦 <b>حجم صرافی‌ها از CoinGecko</b>"
    ])

    for name, volume in exchanges:
        lines.append(f"• {name}: ${volume:,.0f}")

    lines.extend([
        "",
        "📥 <b>Netflow</b>"
    ])

    if netflow is None:
        lines.append("اطلاعات Netflow در دسترس نیست.")
    else:
        lines.append(
            f"آخرین مقدار ارائه‌شده: {netflow:,.2f} BTC"
        )
        lines.append(
            "این مقدار به‌تنهایی اثبات خرید یا فروش نیست."
        )

    lines.extend([
        "",
        "━━━━━━━━━━━━━━━━━━",
        "🧠 <b>جمع‌بندی چندتایم‌فریمی</b>",
        f"نتیجه: {overall}",
        f"امتیاز صعودی: {total_bull}",
        f"امتیاز نزولی: {total_bear}",
        "",
        "⚠️ این گزارش ابزار کمکی تحلیل است، نه تضمین قیمت."
    ])

    return "\n".join(lines)


# ==========================================
# TELEGRAM
# ==========================================

def send_telegram(message):
    if not BOT_TOKEN or not CHAT_ID:
        raise ValueError("تنظیمات تلگرام ناقص است")

    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"

    chunks = []
    current = ""

    for line in message.split("\n"):
        if len(current) + len(line) > 3800:
            chunks.append(current)
            current = ""

        current += line + "\n"

    if current:
        chunks.append(current)

    for chunk in chunks:
        response = session.post(
            url,
            json={
                "chat_id": CHAT_ID,
                "text": chunk,
                "parse_mode": "HTML"
            },
            timeout=20
        )

        response.raise_for_status()

        if not response.json().get("ok"):
            raise RuntimeError("Telegram send failed")

    print("Report sent successfully")


if __name__ == "__main__":
    try:
        report = build_report()
        print(report)
        send_telegram(report)

    except Exception as error:
        print("ERROR:", error)
        try:
            send_telegram(
                "❌ خطای ربات:\n" + str(error)[:1000]
            )
        except Exception:
            pass
