import os
import requests

BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "").strip()

SYMBOL = "BTCUSDT"
BASE = "https://data-api.binance.vision"
TIMEOUT = 15

session = requests.Session()
session.headers.update({"User-Agent": "BTC-15m-Price-Action/1.0"})


def get_json(url, params=None):
    response = session.get(url, params=params, timeout=TIMEOUT)
    response.raise_for_status()
    return response.json()


def analyze_market():
    # Use only 15-minute OHLC candles; exclude the still-forming candle.
    candles = get_json(
        f"{BASE}/api/v3/klines",
        {"symbol": SYMBOL, "interval": "15m", "limit": 13}
    )
    if not isinstance(candles, list) or len(candles) < 10:
        raise RuntimeError("کندل ۱۵ دقیقه کافی دریافت نشد")

    closed = candles[:-1]
    recent = closed[-6:]
    previous = closed[-12:-6] if len(closed) >= 12 else closed[:-6]

    def values(rows, index):
        return [float(row[index]) for row in rows]

    recent_open = values(recent, 1)
    recent_high = values(recent, 2)
    recent_low = values(recent, 3)
    recent_close = values(recent, 4)
    previous_high = values(previous, 2)
    previous_low = values(previous, 3)
    previous_close = values(previous, 4)

    live = float(get_json(
        f"{BASE}/api/v3/ticker/price", {"symbol": SYMBOL}
    )["price"])

    # Pure price action: candle bodies, swing structure and live price.
    bullish_bodies = sum(c > o for o, c in zip(recent_open, recent_close))
    bearish_bodies = sum(c < o for o, c in zip(recent_open, recent_close))

    higher_structure = (
        max(recent_high[-3:]) > max(recent_high[:3])
        and min(recent_low[-3:]) > min(recent_low[:3])
    )
    lower_structure = (
        max(recent_high[-3:]) < max(recent_high[:3])
        and min(recent_low[-3:]) < min(recent_low[:3])
    )

    recent_average = sum(recent_close) / len(recent_close)
    previous_average = sum(previous_close) / len(previous_close)
    score = 0

    score += 2 if higher_structure else -2 if lower_structure else 0
    score += 1 if bullish_bodies > bearish_bodies else -1 if bearish_bodies > bullish_bodies else 0
    score += 1 if recent_average > previous_average else -1 if recent_average < previous_average else 0
    score += 1 if live > recent_close[-1] else -1 if live < recent_close[-1] else 0

    direction = "🟢 احتمال صعود" if score >= 0 else "🔴 احتمال نزول"
    return live, direction


def send_telegram(message):
    if not BOT_TOKEN or not CHAT_ID:
        raise RuntimeError("توکن یا شناسه تلگرام تنظیم نشده است")
    response = session.post(
        f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage",
        json={"chat_id": CHAT_ID, "text": message},
        timeout=20
    )
    response.raise_for_status()
    result = response.json()
    if not result.get("ok"):
        raise RuntimeError(f"ارسال تلگرام ناموفق: {result.get('description')}")
    print(f"Telegram send success: message_id={result['result']['message_id']}", flush=True)


def main():
    price, direction = analyze_market()
    message = (
        "🐋 BTC | تحلیل رفتار قیمت | ۱۵ دقیقه\n"
        f"💰 قیمت زنده: {price:,.2f} دلار\n"
        f"🎯 جهت احتمالی حرکت: {direction}"
    )
    print(message, flush=True)
    send_telegram(message)


if __name__ == "__main__":
    main()
