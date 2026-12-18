
import os
import time
import requests
from datetime import datetime, timezone

# ==========================================
# CONFIG
# ==========================================

BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")

SYMBOL = "BTCUSDT"
BINANCE = "https://data-api.binance.vision"

TIMEFRAMES = {
    "5m": "۵ دقیقه",
    "15m": "۱۵ دقیقه",
    "30m": "۳۰ دقیقه",
    "1h": "۱ ساعته",
    "4h": "۴ ساعته",
    "1d": "روزانه"
}

session = requests.Session()
session.headers.update({
    "User-Agent": "BTC-Accumulation-Analyzer/5.0"
})


# ==========================================
# HTTP
# ==========================================

def get_json(url, params=None):
    response = session.get(
        url,
        params=params,
        timeout=25
    )
    response.raise_for_status()
    return response.json()


# ==========================================
# REAL BINANCE CANDLES
# ==========================================

def get_klines(interval):

    data = get_json(
        BINANCE + "/api/v3/klines",
        {
            "symbol": SYMBOL,
            "interval": interval,
            "limit": 100
        }
    )

    now = int(time.time() * 1000)
    candles = []

    for x in data:

        # حذف کندل باز
        if int(x[6]) >= now:
            continue

        candles.append({
            "time": int(x[0]),
            "open": float(x[1]),
            "high": float(x[2]),
            "low": float(x[3]),
            "close": float(x[4]),
            "volume": float(x[5]),

            # حجم خرید تهاجمی
            "buy_volume": float(x[9])
        })

    if len(candles) < 25:
        raise ValueError(
            f"کندل کافی نیست: {interval}"
        )

    return candles


# ==========================================
# ACCUMULATION / DISTRIBUTION ENGINE
# ==========================================

def analyze_accumulation(candles):

    recent = candles[-20:]

    total_volume = sum(
        c["volume"] for c in recent
    )

    buy_volume = sum(
        c["buy_volume"] for c in recent
    )

    sell_volume = total_volume - buy_volume

    if total_volume <= 0:
        return "خنثی"

    # Volume Delta
    delta = (
        (buy_volume - sell_volume)
        / total_volume
    )

    # Price change over the same window
    price_change = (
        (recent[-1]["close"] / recent[0]["open"]) - 1
    ) * 100

    # Average volume comparison
    previous = candles[-40:-20]

    previous_avg = (
        sum(c["volume"] for c in previous) / 20
    )

    recent_avg = total_volume / 20

    volume_ratio = (
        recent_avg / previous_avg
        if previous_avg > 0 else 0
    )

    # Low activity = insufficient evidence
    if volume_ratio < 0.65:
        return "خنثی"

    # Accumulation
    if delta >= 0.10 and price_change >= -0.80:
        return "انباشت"

    # Distribution
    if delta <= -0.10 and price_change <= 0.80:
        return "توزیع"

    return "خنثی"


# ==========================================
# ALL TIMEFRAMES
# ==========================================

def build_report():

    results = {}

    for interval, label in TIMEFRAMES.items():

        candles = get_klines(interval)

        results[label] = analyze_accumulation(
            candles
        )

        time.sleep(0.3)

    lines = [
        "🐋 BTC WHALE ANALYZER V5",
        "━━━━━━━━━━━━━━━━━━",
        "📊 وضعیت انباشت و توزیع بیت‌کوین",
        "",
    ]

    for label, status in results.items():

        if status == "انباشت":
            emoji = "🟢"

        elif status == "توزیع":
            emoji = "🔴"

        else:
            emoji = "⚪"

        lines.append(
            f"{emoji} {label}: {status}"
        )

    lines.extend([
        "",
        "━━━━━━━━━━━━━━━━━━",
        "🟢 انباشت | 🔴 توزیع | ⚪ خنثی",
        "",
        "منبع کندل: Binance",
        "مبنای تحلیل: Volume Delta و Price Action",
        datetime.now(timezone.utc).strftime(
            "%Y-%m-%d %H:%M UTC"
        )
    ])

    return "\n".join(lines)


# ==========================================
# TELEGRAM
# ==========================================

def send_telegram(message):

    if not BOT_TOKEN or not CHAT_ID:
        raise ValueError(
            "تنظیمات تلگرام ناقص است"
        )

    url = (
        f"https://api.telegram.org/"
        f"bot{BOT_TOKEN}/sendMessage"
    )

    response = session.post(
        url,
        json={
            "chat_id": CHAT_ID,
            "text": message
        },
        timeout=20
    )

    response.raise_for_status()

    result = response.json()

    if not result.get("ok"):
        raise RuntimeError(
            "Telegram send failed"
        )


# ==========================================
# MAIN
# ==========================================

if __name__ == "__main__":

    try:
        report = build_report()

        print(report)

        send_telegram(report)

        print("Report sent successfully")

    except Exception as error:

        print("ERROR:", error)

        try:
            send_telegram(
                "❌ خطای تحلیل ربات:\n"
                + str(error)[:1000]
            )
        except Exception:
            pass
