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
    # Use completed 15-minute candles only for the main decision.
    candles = get_json(
        f"{BASE}/api/v3/klines",
        {"symbol": SYMBOL, "interval": "15m", "limit": 13}
    )
    if not isinstance(candles, list) or len(candles) < 13:
        raise RuntimeError("کندل ۱۵ دقیقه کافی دریافت نشد")

    closed = candles[:-1]
    recent = closed[-6:]
    previous = closed[-12:-6]

    def values(rows, index):
        return [float(row[index]) for row in rows]

    opens = values(recent, 1)
    highs = values(recent, 2)
    lows = values(recent, 3)
    closes = values(recent, 4)
    previous_closes = values(previous, 4)

    live = float(get_json(
        f"{BASE}/api/v3/ticker/price", {"symbol": SYMBOL}
    )["price"])

    bullish_count = sum(c > o for o, c in zip(opens, closes))
    bearish_count = sum(c < o for o, c in zip(opens, closes))

    higher_structure = (
        max(highs[-3:]) > max(highs[:3])
        and min(lows[-3:]) > min(lows[:3])
    )
    lower_structure = (
        max(highs[-3:]) < max(highs[:3])
        and min(lows[-3:]) < min(lows[:3])
    )

    recent_average = sum(closes) / len(closes)
    previous_average = sum(previous_closes) / len(previous_closes)

    last_two_up = all(c > o for o, c in zip(opens[-2:], closes[-2:]))
    last_two_down = all(c < o for o, c in zip(opens[-2:], closes[-2:]))

    # Normal trend confirmation: 4 of 6 candles, structure, and two
    # consecutive closes in the same direction.
    normal_up = (
        bullish_count >= 4 and higher_structure and last_two_up
        and recent_average > previous_average
    )
    normal_down = (
        bearish_count >= 4 and lower_structure and last_two_down
        and recent_average < previous_average
    )

    # Fast-move override: a completed candle must break the prior five-candle
    # extreme and have a body at least as large as the average prior candle
    # range. This catches a genuine impulse without reacting to tiny live ticks.
    prior_ranges = [
        float(row[2]) - float(row[3]) for row in closed[-6:-1]
    ]
    average_prior_range = sum(prior_ranges) / len(prior_ranges)
    last_body = abs(closes[-1] - opens[-1])
    strong_body = last_body >= average_prior_range
    breakout_up = (
        closes[-1] > max(highs[:-1])
        and closes[-1] > opens[-1]
        and strong_body
    )
    breakout_down = (
        closes[-1] < min(lows[:-1])
        and closes[-1] < opens[-1]
        and strong_body
    )

    if normal_up or breakout_up:
        direction = "🟢 احتمال صعود"
    elif normal_down or breakout_down:
        direction = "🔴 احتمال نزول"
    else:
        direction = "⚪ صبر کن؛ جهت هنوز تأیید نشده"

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
