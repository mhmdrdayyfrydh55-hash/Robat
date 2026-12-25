import os
import requests

BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "").strip()

SYMBOL = "BTCUSDT"
BASE = "https://data-api.binance.vision"
TIMEOUT = 15

session = requests.Session()
session.headers.update({"User-Agent": "BTC-15m-Price-Action/1.1"})


def get_json(url, params=None):
    response = session.get(url, params=params, timeout=TIMEOUT)
    response.raise_for_status()
    return response.json()


def analyze_market():
    # 12 closed candles plus the currently forming 15-minute candle.
    candles = get_json(
        f"{BASE}/api/v3/klines",
        {"symbol": SYMBOL, "interval": "15m", "limit": 13}
    )
    if not isinstance(candles, list) or len(candles) < 13:
        raise RuntimeError("کندل ۱۵ دقیقه کافی دریافت نشد")

    closed = candles[:-1]
    recent = closed[-6:]
    previous = closed[-12:-6]
    live_candle = candles[-1]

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
    live_open = float(live_candle[1])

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

    normal_up = (
        bullish_count >= 4 and higher_structure and last_two_up
        and recent_average > previous_average
    )
    normal_down = (
        bearish_count >= 4 and lower_structure and last_two_down
        and recent_average < previous_average
    )

    # Strong completed-candle breakout.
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

    # Read the forming candle too. Require a meaningful move from its open
    # and movement beyond the last closed close, not just a tiny price tick.
    average_range = sum(
        float(row[2]) - float(row[3]) for row in recent
    ) / len(recent)
    live_threshold = max(average_range * 0.25, live_open * 0.00012)
    live_move = live - live_open

    live_up = live_move >= live_threshold and live > closes[-1]
    live_down = live_move <= -live_threshold and live < closes[-1]

    confirmed_up = normal_up or breakout_up
    confirmed_down = normal_down or breakout_down

    # A fresh candle opposing the established direction means WAIT;
    # it does not instantly reverse the signal.
    if confirmed_up and live_down:
        direction = "⚪ صبر کن؛ حرکت تازه خلاف روند قبلی است"
    elif confirmed_down and live_up:
        direction = "⚪ صبر کن؛ حرکت تازه خلاف روند قبلی است"
    elif confirmed_up:
        direction = "🟢 احتمال صعود"
    elif confirmed_down:
        direction = "🔴 احتمال نزول"
    elif live_up and (
        bullish_count >= 3 or higher_structure or closes[-1] > closes[-2]
    ):
        direction = "🟢 احتمال صعود"
    elif live_down and (
        bearish_count >= 3 or lower_structure or closes[-1] < closes[-2]
    ):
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
