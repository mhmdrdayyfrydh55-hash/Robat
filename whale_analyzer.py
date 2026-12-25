import os
import json
import base64
import requests

BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "").strip()
GITHUB_TOKEN = os.getenv("GITHUB_TOKEN", "").strip()
GITHUB_REPOSITORY = os.getenv("GITHUB_REPOSITORY", "").strip()
GITHUB_REF_NAME = os.getenv("GITHUB_REF_NAME", "main").strip()
STATE_PATH = "signal_memory.json"

SYMBOL = "BTCUSDT"
BASE = "https://data-api.binance.vision"
TIMEOUT = 15

session = requests.Session()
session.headers.update({"User-Agent": "BTC-15m-Price-Action/2.0"})


def get_json(url, params=None):
    response = session.get(url, params=params, timeout=TIMEOUT)
    response.raise_for_status()
    return response.json()


def github_headers():
    if not GITHUB_TOKEN or not GITHUB_REPOSITORY:
        raise RuntimeError("دسترسی GitHub برای حفظ جهت قبلی تنظیم نشده است")
    return {
        "Authorization": f"Bearer {GITHUB_TOKEN}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28"
    }


def load_previous_direction():
    url = f"https://api.github.com/repos/{GITHUB_REPOSITORY}/contents/{STATE_PATH}"
    response = session.get(
        url,
        headers=github_headers(),
        params={"ref": GITHUB_REF_NAME},
        timeout=TIMEOUT
    )
    if response.status_code == 404:
        return None, None
    response.raise_for_status()
    item = response.json()
    raw = base64.b64decode(item["content"]).decode("utf-8")
    state = json.loads(raw)
    direction = state.get("last_direction")
    if direction not in ("UP", "DOWN"):
        direction = None
    return direction, item["sha"]


def save_direction(direction, sha):
    url = f"https://api.github.com/repos/{GITHUB_REPOSITORY}/contents/{STATE_PATH}"
    content = base64.b64encode(
        (json.dumps({"last_direction": direction}, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    ).decode("ascii")
    payload = {
        "message": "Update BTC 15m signal memory",
        "content": content,
        "branch": GITHUB_REF_NAME
    }
    if sha:
        payload["sha"] = sha

    response = session.put(
        url,
        headers=github_headers(),
        json=payload,
        timeout=TIMEOUT
    )
    response.raise_for_status()


def analyze_market():
    # The job runs one minute after each new 15m candle begins.
    # Signals are based only on completed 15m candles, never on a noisy
    # one-minute fragment of the new candle.
    candles = get_json(
        f"{BASE}/api/v3/klines",
        {"symbol": SYMBOL, "interval": "15m", "limit": 5}
    )
    if not isinstance(candles, list) or len(candles) < 4:
        raise RuntimeError("کندل ۱۵ دقیقه کافی دریافت نشد")

    closed = candles[:-1]
    last_three = closed[-3:]
    last_two = closed[-2:]

    def candle_direction(row):
        open_price = float(row[1])
        close_price = float(row[4])
        if close_price > open_price:
            return "UP"
        if close_price < open_price:
            return "DOWN"
        return "FLAT"

    directions = [candle_direction(row) for row in last_three]
    two_directions = [candle_direction(row) for row in last_two]

    previous_direction, state_sha = load_previous_direction()

    if previous_direction == "UP":
        # Do not reverse a buy-side signal until three completed candles
        # confirm the opposite direction.
        direction = "DOWN" if directions == ["DOWN", "DOWN", "DOWN"] else "UP"
    elif previous_direction == "DOWN":
        # Do not reverse a sell-side signal until three completed candles
        # confirm the opposite direction.
        direction = "UP" if directions == ["UP", "UP", "UP"] else "DOWN"
    else:
        # First signal: two consecutive completed candles are sufficient.
        if two_directions == ["UP", "UP"]:
            direction = "UP"
        elif two_directions == ["DOWN", "DOWN"]:
            direction = "DOWN"
        else:
            direction = None

    if direction and direction != previous_direction:
        save_direction(direction, state_sha)

    live_price = float(get_json(
        f"{BASE}/api/v3/ticker/price", {"symbol": SYMBOL}
    )["price"])

    if direction == "UP":
        label = "🟢 احتمال صعود"
    elif direction == "DOWN":
        label = "🔴 احتمال نزول"
    else:
        label = "⚪ صبر کن؛ هنوز دو کندل هم‌جهت تشکیل نشده"

    return live_price, label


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
    print(
        f"Telegram send success: message_id={result['result']['message_id']}",
        flush=True
    )


def main():
    price, direction = analyze_market()
    message = (
        "🐋 BTC | تحلیل ۱۵ دقیقه‌ای\n"
        f"💰 قیمت زنده: {price:,.2f} دلار\n"
        f"🎯 جهت احتمالی حرکت: {direction}"
    )
    print(message, flush=True)
    send_telegram(message)


if __name__ == "__main__":
    main()
