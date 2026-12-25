import os
import json
import base64
from datetime import datetime, timezone
import requests

# BTC ICHIMOKU COMBINED V2
# Run every 5 minutes. Signal trend uses only closed 15m/1h/4h candles.
# Live price and open-position exits are checked every run.

BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "").strip()
GITHUB_TOKEN = os.getenv("GITHUB_TOKEN", "").strip()
GITHUB_REPOSITORY = os.getenv("GITHUB_REPOSITORY", "").strip()
GITHUB_REF_NAME = os.getenv("GITHUB_REF_NAME", "main").strip()
SYMBOL = "BTCUSDT"
BASE = "https://data-api.binance.vision"
STATE_PATH = "signal_state.json"
TIMEOUT = 15
SESSION = requests.Session()
SESSION.headers.update({"User-Agent": "BTC-Ichimoku-Combined/2.0", "Accept": "application/json"})


def log(message):
    print(str(message), flush=True)


def get_json(url, params=None):
    response = SESSION.get(url, params=params, timeout=TIMEOUT)
    response.raise_for_status()
    return response.json()


def midpoint(highs, lows, period, end=None):
    end = len(highs) if end is None else end
    start = end - period
    if start < 0:
        return None
    return (max(highs[start:end]) + min(lows[start:end])) / 2.0


def ichimoku(interval, label):
    raw = get_json(f"{BASE}/api/v3/klines", {
        "symbol": SYMBOL, "interval": interval, "limit": 120
    })
    if not isinstance(raw, list) or len(raw) < 80:
        raise RuntimeError(f"کندل کافی برای ایچیموکو {label} نیست")
    rows = raw[:-1]  # exclude the currently forming candle
    highs = [float(r[2]) for r in rows]
    lows = [float(r[3]) for r in rows]
    closes = [float(r[4]) for r in rows]
    tenkan = midpoint(highs, lows, 9)
    kijun = midpoint(highs, lows, 26)
    cloud_index = len(rows) - 1 - 26
    tenkan_old = midpoint(highs[:cloud_index + 1], lows[:cloud_index + 1], 9)
    kijun_old = midpoint(highs[:cloud_index + 1], lows[:cloud_index + 1], 26)
    span_a = (tenkan_old + kijun_old) / 2.0
    span_b = midpoint(highs[:cloud_index + 1], lows[:cloud_index + 1], 52)
    top, bottom = max(span_a, span_b), min(span_a, span_b)
    candle_close = closes[-1]
    if candle_close > top and tenkan > kijun:
        status, label_status = "BULL", "صعودی"
    elif candle_close < bottom and tenkan < kijun:
        status, label_status = "BEAR", "نزولی"
    else:
        status, label_status = "NEUTRAL", "خنثی"
    return {
        "interval": label, "status": status, "status_fa": label_status,
        "price": candle_close, "tenkan": tenkan, "kijun": kijun,
        "cloud_top": top, "cloud_bottom": bottom,
        "candle_time": int(rows[-1][0])
    }


def get_market():
    ticker = get_json(f"{BASE}/api/v3/ticker/price", {"symbol": SYMBOL})
    return float(ticker["price"])


def analyze_ichimoku(live_price):
    tf15 = ichimoku("15m", "۱۵ دقیقه")
    tf1h = ichimoku("1h", "۱ ساعت")
    tf4h = ichimoku("4h", "۴ ساعت")
    if (live_price > tf15["cloud_top"] and
            tf15["tenkan"] > tf15["kijun"] and
            tf1h["status"] == "BULL" and tf4h["status"] == "BULL"):
        signal = "LONG"
        reason = "قیمت بالای ابر ۱۵ دقیقه و تأیید روند ۱ و ۴ ساعت"
    elif (live_price < tf15["cloud_bottom"] and
            tf15["tenkan"] < tf15["kijun"] and
            tf1h["status"] == "BEAR" and tf4h["status"] == "BEAR"):
        signal = "SHORT"
        reason = "قیمت زیر ابر ۱۵ دقیقه و تأیید روند ۱ و ۴ ساعت"
    else:
        signal = "WAIT"
        missing = []
        if tf15["status"] == "NEUTRAL":
            missing.append("روند ۱۵ دقیقه خنثی است")
        elif tf15["status"] == "BULL" and live_price <= tf15["cloud_top"]:
            missing.append("قیمت هنوز بالای ابر ۱۵ دقیقه نیست")
        elif tf15["status"] == "BEAR" and live_price >= tf15["cloud_bottom"]:
            missing.append("قیمت هنوز زیر ابر ۱۵ دقیقه نیست")
        if tf1h["status"] != tf4h["status"]:
            missing.append("روند ۱ و ۴ ساعت هم‌جهت نیست")
        elif tf1h["status"] == "NEUTRAL":
            missing.append("تأیید ۱ و ۴ ساعت خنثی است")
        elif tf1h["status"] != tf15["status"]:
            missing.append("روند ۱۵ دقیقه با تأیید تایم‌های بالاتر یکسان نیست")
        reason = "؛ ".join(missing) if missing else "شرایط ورود کامل نشده است"
    return {
        "candidate": signal, "reason": reason,
        "candle_time": tf15["candle_time"],
        "timeframes": [tf15, tf1h, tf4h]
    }


def default_state():
    return {
        "strategy_version": "ICHIMOKU_COMBINED_V2",
        "last_candle": 0,
        "paper_position": None
    }


def state_url():
    return f"https://api.github.com/repos/{GITHUB_REPOSITORY}/contents/{STATE_PATH}"


def gh_headers():
    if not GITHUB_TOKEN or not GITHUB_REPOSITORY:
        raise RuntimeError("دسترسی ذخیره وضعیت گیت‌هاب تنظیم نشده است")
    return {
        "Authorization": f"Bearer {GITHUB_TOKEN}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28"
    }


def load_state():
    response = SESSION.get(
        state_url(), headers=gh_headers(),
        params={"ref": GITHUB_REF_NAME}, timeout=TIMEOUT
    )
    if response.status_code == 404:
        return default_state()
    response.raise_for_status()
    payload = response.json()
    state = json.loads(base64.b64decode(payload["content"]).decode("utf-8"))
    if state.get("strategy_version") != "ICHIMOKU_COMBINED_V2":
        state = default_state()
    state["_sha"] = payload.get("sha")
    return state


def save_state(state):
    clean = {k: v for k, v in state.items() if not k.startswith("_")}
    content = base64.b64encode(
        json.dumps(clean, ensure_ascii=False, indent=2).encode("utf-8")
    ).decode("ascii")
    payload = {
        "message": "Persist BTC Ichimoku position state",
        "content": content,
        "branch": GITHUB_REF_NAME
    }
    if state.get("_sha"):
        payload["sha"] = state["_sha"]
    response = SESSION.put(
        state_url(), headers=gh_headers(), json=payload, timeout=TIMEOUT
    )
    if response.status_code not in (200, 201):
        raise RuntimeError(
            f"ذخیره وضعیت ناموفق: {response.status_code} {response.text[:200]}"
        )


def manage_position(state, analysis, price, new_candle):
    signal = analysis["candidate"]
    tf15, tf1h, tf4h = analysis["timeframes"]
    pos = state.get("paper_position")

    # Existing simulated position: check the exit conditions on every 5m run.
    if pos and pos.get("status") == "OPEN":
        side = pos["side"]
        if side == "LONG":
            reasons = []
            if price < tf15["kijun"]:
                reasons.append("قیمت زنده زیر سطح مبنای خروج ۱۵ دقیقه")
            if tf15["tenkan"] < tf15["kijun"]:
                reasons.append("جهت روند ۱۵ دقیقه نزولی شده")
            if tf1h["status"] != "BULL" or tf4h["status"] != "BULL":
                reasons.append("تأیید صعودی ۱ یا ۴ ساعت از بین رفته")
        else:
            reasons = []
            if price > tf15["kijun"]:
                reasons.append("قیمت زنده بالای سطح مبنای خروج ۱۵ دقیقه")
            if tf15["tenkan"] > tf15["kijun"]:
                reasons.append("جهت روند ۱۵ دقیقه صعودی شده")
            if tf1h["status"] != "BEAR" or tf4h["status"] != "BEAR":
                reasons.append("تأیید نزولی ۱ یا ۴ ساعت از بین رفته")
        if reasons:
            pnl = ((price / pos["entry"]) - 1.0) * 100.0
            if side == "SHORT":
                pnl = -pnl
            pos.update({
                "status": "CLOSED", "exit": round(price, 2),
                "pnl_pct": round(pnl, 3),
                "exit_reason": "؛ ".join(reasons)
            })
            state["paper_position"] = None
            return {
                "kind": "CLOSE", "side": side, "entry": pos["entry"],
                "exit": round(price, 2), "pnl_pct": round(pnl, 3),
                "reason": pos["exit_reason"]
            }
        return {"kind": "HOLD", "side": side, "entry": pos["entry"]}

    # New simulated entries are considered only once per newly closed 15m candle.
    if not new_candle:
        return None
    if signal in ("LONG", "SHORT"):
        state["paper_position"] = {
            "status": "OPEN", "side": signal, "entry": round(price, 2),
            "entry_time": analysis["candle_time"]
        }
        return {"kind": "OPEN", "side": signal, "entry": round(price, 2)}
    return None


def signal_label(signal):
    return {
        "LONG": "🟢 سیگنال خرید",
        "SHORT": "🔴 سیگنال فروش",
        "WAIT": "⚪ فعلاً ورود نکن"
    }[signal]


def make_report(price, analysis, position_event):
    lines = [
        "🐋 BTC | بررسی یکپارچه هر ۵ دقیقه",
        f"💰 قیمت لحظه‌ای: {price:,.2f} دلار",
        f"🎯 وضعیت: {signal_label(analysis['candidate'])}",
        f"📌 دلیل: {analysis['reason']}"
    ]
    for tf in analysis["timeframes"]:
        stamp = datetime.fromtimestamp(
            tf["candle_time"] / 1000, tz=timezone.utc
        ).strftime("%Y-%m-%d %H:%M UTC")
        lines.append(
            f"☁️ {tf['interval']}: {tf['status_fa']} | "
            f"آخرین کندل بسته‌شده: {stamp}"
        )
    if position_event:
        side_fa = "خرید" if position_event["side"] == "LONG" else "فروش"
        if position_event["kind"] == "OPEN":
            lines.append(
                f"🟢 ورود فرضی {side_fa} ثبت شد: "
                f"{position_event['entry']:,.2f} دلار"
            )
        elif position_event["kind"] == "CLOSE":
            result = (
                "سود" if position_event["pnl_pct"] > 0 else
                "زیان" if position_event["pnl_pct"] < 0 else "سر‌به‌سر"
            )
            lines.append(
                f"🔴 معامله فرضی را ببند | خروج: {position_event['exit']:,.2f} "
                f"| نتیجه: {result} {position_event['pnl_pct']:+.2f}%"
            )
            lines.append(f"علت خروج: {position_event['reason']}")
        else:
            lines.append(
                f"⏳ معامله فرضی {side_fa} باز است | "
                f"ورود: {position_event['entry']:,.2f} دلار"
            )
    else:
        lines.append("📍 معامله فرضی بازی ثبت نشده است.")
    lines.append("ℹ️ ورود و خروج این ربات شبیه‌سازی‌شده است؛ از معاملات واقعی صرافی خبر ندارد.")
    return "\n".join(lines)


def telegram_send(message):
    if not BOT_TOKEN or not CHAT_ID:
        raise RuntimeError("توکن یا شناسه تلگرام تنظیم نشده است")
    response = SESSION.post(
        f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage",
        json={"chat_id": CHAT_ID, "text": message, "disable_web_page_preview": True},
        timeout=20
    )
    response.raise_for_status()
    data = response.json()
    if not data.get("ok"):
        raise RuntimeError(f"ارسال تلگرام ناموفق: {data.get('description')}")
    log(f"Telegram send success: message_id={(data.get('result') or {}).get('message_id')}")


def main():
    log("Starting combined BTC Ichimoku analyzer — every 5 minutes")
    price = get_market()
    analysis = analyze_ichimoku(price)
    state = load_state()
    new_candle = analysis["candle_time"] > int(state.get("last_candle", 0))
    old_position = json.dumps(state.get("paper_position"), sort_keys=True)
    event = manage_position(state, analysis, price, new_candle)
    if new_candle:
        state["last_candle"] = analysis["candle_time"]
    new_position = json.dumps(state.get("paper_position"), sort_keys=True)
    if new_candle or old_position != new_position:
        save_state(state)
    report = make_report(price, analysis, event)
    log("\n" + report + "\n")
    telegram_send(report)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        log(f"FATAL: {exc}")
        raise
