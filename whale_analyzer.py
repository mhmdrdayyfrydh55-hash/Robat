
import os
import time
import requests
from datetime import datetime, timezone

# ==============================
# BTC WHALE ANALYZER V6
# ==============================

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
    "User-Agent": "BTC-WHALE-ANALYZER-V6"
})


def get_json(url, params=None):
    response = session.get(
        url, params=params, timeout=25
    )
    response.raise_for_status()
    return response.json()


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
        # فقط کندل بسته شده
        if int(x[6]) >= now:
            continue

        candles.append({
            "open": float(x[1]),
            "high": float(x[2]),
            "low": float(x[3]),
            "close": float(x[4]),
            "volume": float(x[5]),
            "buy_volume": float(x[9])
        })

    if len(candles) < 45:
        raise ValueError("کندل کافی نیست")

    return candles


def analyze(candles):

    recent = candles[-20:]
    previous = candles[-40:-20]

    total_volume = sum(c["volume"] for c in recent)

    if total_volume <= 0:
        return "خنثی"

    buy_volume = sum(c["buy_volume"] for c in recent)
    sell_volume = total_volume - buy_volume

    # فشار خرید و فروش
    delta = (buy_volume - sell_volume) / total_volume

    # تغییر قیمت
    price_change = (
        recent[-1]["close"] / recent[0]["open"] - 1
    ) * 100

    # نسبت حجم معاملات
    previous_avg = sum(
        c["volume"] for c in previous
    ) / len(previous)

    recent_avg = total_volume / len(recent)

    volume_ratio = (
        recent_avg / previous_avg
        if previous_avg > 0 else 0
    )

    # قدرت بسته شدن کندل ها
    candle_pressure = 0

    for c in recent:
        candle_range = c["high"] - c["low"]

        if candle_range <= 0:
            continue

        position = (
            (c["close"] - c["low"]) / candle_range
        )

        pressure = (position * 2) - 1

        candle_pressure += pressure * c["volume"]

    candle_pressure /= total_volume

    # امتیاز انباشت و توزیع
    accumulation = 0
    distribution = 0

    # فشار معاملات
    accumulation += max(0, delta) * 8
    distribution += max(0, -delta) * 8

    # قدرت کندل ها
    accumulation += max(0, candle_pressure) * 2.5
    distribution += max(0, -candle_pressure) * 2.5

    # حجم معاملات
    if volume_ratio >= 0.80:
        accumulation += 0.4
        distribution += 0.4

    if volume_ratio >= 1.20:
        accumulation += 0.4
        distribution += 0.4

    # رفتار قیمت و جذب سفارش ها
    if delta > 0.07 and price_change >= -0.80:
        accumulation += 0.8

    if delta < -0.07 and price_change <= 0.80:
        distribution += 0.8

    # تأیید حرکت قیمت
    if price_change > 0.30:
        accumulation += 0.5

    if price_change < -0.30:
        distribution += 0.5

    # حجم بسیار پایین: عدم اطمینان
    if volume_ratio < 0.65:
        return "خنثی"

    # اختلاف امتیاز باید معنی دار باشد
    difference = abs(accumulation - distribution)

    if accumulation >= 1.7 and difference >= 0.65:
        return "انباشت"

    if distribution >= 1.7 and difference >= 0.65:
        return "توزیع"

    return "خنثی"


def build_report():

    lines = [
        "🐋 BTC WHALE ANALYZER V6",
        "━━━━━━━━━━━━━━━━━━",
        "📊 وضعیت انباشت و توزیع بیت‌کوین",
        ""
    ]

    for interval, label in TIMEFRAMES.items():

        try:
            candles = get_klines(interval)
            status = analyze(candles)

            emoji = (
                "🟢" if status == "انباشت"
                else "🔴" if status == "توزیع"
                else "⚪"
            )

            lines.append(
                f"{emoji} {label}: {status}"
            )

        except Exception as error:
            lines.append(
                f"⚠️ {label}: خطای دریافت اطلاعات"
            )

            print(interval, error)

        time.sleep(0.4)

    lines.extend([
        "",
        "━━━━━━━━━━━━━━━━━━",
        "🟢 انباشت | 🔴 توزیع | ⚪ خنثی",
        "",
        "تحلیل: Volume Delta + Candle Pressure",
        "منبع داده: Binance",
        datetime.now(timezone.utc).strftime(
            "%Y-%m-%d %H:%M UTC"
        )
    ])

    return "\n".join(lines)


def send_telegram(message):

    if not BOT_TOKEN or not CHAT_ID:
        raise ValueError("تنظیمات تلگرام ناقص است")

    url = (
        f"https://api.telegram.org/bot"
        f"{BOT_TOKEN}/sendMessage"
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
        raise RuntimeError("Telegram send failed")


if __name__ == "__main__":

    try:
        report = build_report()

        print(report)

        send_telegram(report)

        print("V6 Report sent successfully")

    except Exception as error:

        print("ERROR:", error)

        try:
            send_telegram(
                "❌ خطای ربات V6:\n" + str(error)[:1000]
            )
        except Exception:
            pass
