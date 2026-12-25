import os
import json
import time
import base64
from datetime import datetime, timezone
import requests

# BTC ICHIMOKU ONLY V1
# Signal timeframe: 15m. Trend confirmation: 1h + 4h.
# No EMA, ATR, volume, liquidity sweep, order book, trade delta or funding logic.

BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "").strip()
GITHUB_TOKEN = os.getenv("GITHUB_TOKEN", "").strip()
GITHUB_REPOSITORY = os.getenv("GITHUB_REPOSITORY", "").strip()
GITHUB_REF_NAME = os.getenv("GITHUB_REF_NAME", "main").strip()
SYMBOL = "BTCUSDT"
BASE = "https://data-api.binance.vision"
STATE_PATH = "signal_state.json"
TIMEOUT = 15
REPORT_INTERVAL_SECONDS = 900
SESSION = requests.Session()
SESSION.headers.update({"User-Agent": "BTC-Ichimoku-Only/1.0", "Accept": "application/json"})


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
    rows = raw[:-1]  # only fully closed candles
    highs = [float(r[2]) for r in rows]
    lows = [float(r[3]) for r in rows]
    closes = [float(r[4]) for r in rows]
    tenkan = midpoint(highs, lows, 9)
    kijun = midpoint(highs, lows, 26)
    # Cloud currently visible was calculated 26 candles earlier.
    cloud_index = len(rows) - 1 - 26
    tenkan_old = midpoint(highs[:cloud_index + 1], lows[:cloud_index + 1], 9)
    kijun_old = midpoint(highs[:cloud_index + 1], lows[:cloud_index + 1], 26)
    span_a = (tenkan_old + kijun_old) / 2.0
    span_b = midpoint(highs[:cloud_index + 1], lows[:cloud_index + 1], 52)
    top, bottom = max(span_a, span_b), min(span_a, span_b)
    price = closes[-1]
    if price > top and tenkan > kijun:
        status = "BULL"
        label_status = "صعودی"
    elif price < bottom and tenkan < kijun:
        status = "BEAR"
        label_status = "نزولی"
    else:
        status = "NEUTRAL"
        label_status = "خنثی"
    return {
        "interval": label, "status": status, "status_fa": label_status,
        "price": price, "tenkan": tenkan, "kijun": kijun,
        "cloud_top": top, "cloud_bottom": bottom,
        "candle_time": int(rows[-1][0])
    }


def get_market():
    raw = get_json(f"{BASE}/api/v3/klines", {
        "symbol": SYMBOL, "interval": "15m", "limit": 120
    })
    if not isinstance(raw, list) or len(raw) < 80:
        raise RuntimeError("کندل ۱۵ دقیقه کافی نیست")
    rows = raw[:-1]
    candles = [{
        "time": int(r[0]), "open": float(r[1]), "high": float(r[2]),
        "low": float(r[3]), "close": float(r[4])
    } for r in rows]
    ticker = get_json(f"{BASE}/api/v3/ticker/price", {"symbol": SYMBOL})
    price = float(ticker["price"])
    return candles, price


def analyze_ichimoku(live_price):
    tf15 = ichimoku("15m", "۱۵ دقیقه")
    tf1h = ichimoku("1h", "۱ ساعت")
    tf4h = ichimoku("4h", "۴ ساعت")
    # Only Ichimoku conditions are used. Higher timeframes must agree.
    if live_price > tf15["cloud_top"] and tf15["tenkan"] > tf15["kijun"] and tf1h["status"] == "BULL" and tf4h["status"] == "BULL":
        signal, reason = "LONG", "قیمت لحظه‌ای بالای ابر و تنکان بالای کیجون؛ تأیید ۱ و ۴ ساعته"
    elif live_price < tf15["cloud_bottom"] and tf15["tenkan"] < tf15["kijun"] and tf1h["status"] == "BEAR" and tf4h["status"] == "BEAR":
        signal, reason = "SHORT", "قیمت لحظه‌ای زیر ابر و تنکان زیر کیجون؛ تأیید ۱ و ۴ ساعته"
    else:
        signal, reason = "WAIT", "شرایط ایچیموکو در تایم‌فریم‌های ۱۵ دقیقه، ۱ و ۴ ساعت هم‌جهت نیست"
    return {
        "candidate": signal, "reason": reason, "candle_time": tf15["candle_time"], "live_price": live_price,
        "timeframes": [tf15, tf1h, tf4h]
    }


def default_state():
    return {
        "strategy_version": "ICHIMOKU_ONLY_V1",
        "last_candle": 0, "last_sent_time": 0, "last_sent_signal": "",
        "telegram_update_offset": 0, "paper_position": None
    }


def state_url():
    return f"https://api.github.com/repos/{GITHUB_REPOSITORY}/contents/{STATE_PATH}"


def gh_headers():
    if not GITHUB_TOKEN or not GITHUB_REPOSITORY:
        raise RuntimeError("دسترسی ذخیره وضعیت گیت‌هاب تنظیم نشده است")
    return {"Authorization": f"Bearer {GITHUB_TOKEN}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28"}


def load_state():
    response = SESSION.get(state_url(), headers=gh_headers(),
                           params={"ref": GITHUB_REF_NAME}, timeout=TIMEOUT)
    if response.status_code == 404:
        return default_state()
    response.raise_for_status()
    payload = response.json()
    state = json.loads(base64.b64decode(payload["content"]).decode("utf-8"))
    if state.get("strategy_version") != "ICHIMOKU_ONLY_V1":
        log("Resetting old strategy state for Ichimoku-only mode.")
        fresh = default_state()
        fresh["_sha"] = payload.get("sha")
        return fresh
    state["_sha"] = payload.get("sha")
    for key, value in default_state().items():
        state.setdefault(key, value)
    return state


def save_state(state):
    clean = {k: v for k, v in state.items() if not k.startswith("_")}
    content = base64.b64encode(json.dumps(clean, ensure_ascii=False, indent=2).encode()).decode()
    payload = {"message": "Switch BTC bot to Ichimoku-only strategy",
               "content": content, "branch": GITHUB_REF_NAME}
    if state.get("_sha"):
        payload["sha"] = state["_sha"]
    response = SESSION.put(state_url(), headers=gh_headers(),
                           json=payload, timeout=TIMEOUT)
    if response.status_code not in (200, 201):
        raise RuntimeError(f"ذخیره وضعیت ناموفق: {response.status_code} {response.text[:200]}")
    state["_sha"] = response.json()["content"]["sha"]


def telegram_manual_request(state):
    if not BOT_TOKEN or not CHAT_ID:
        return False
    try:
        response = SESSION.get(
            f"https://api.telegram.org/bot{BOT_TOKEN}/getUpdates",
            params={"offset": int(state.get("telegram_update_offset", 0)),
                    "limit": 100, "timeout": 0}, timeout=10)
        response.raise_for_status()
        payload = response.json()
        requested = False
        for update in payload.get("result", []):
            state["telegram_update_offset"] = max(
                int(state.get("telegram_update_offset", 0)),
                int(update.get("update_id", 0)) + 1)
            message = update.get("message") or update.get("edited_message") or {}
            chat = message.get("chat") or {}
            txt = (message.get("text") or "").strip()
            command = txt.split()[0].split("@")[0].lower() if txt else ""
            if str(chat.get("id", "")) == str(CHAT_ID) and (
                command in ("/analyze", "/analysis") or txt == "اجرای تحلیل 🚀"):
                requested = True
        return requested
    except requests.RequestException as exc:
        log(f"Telegram command check error: {exc}")
        return False


def manage_ichimoku_position(state, analysis, price, new_candle):
    if not new_candle:
        return None
    signal = analysis["candidate"]
    tf15, tf1h, tf4h = analysis["timeframes"]
    pos = state.get("paper_position")
    if pos and pos.get("status") == "OPEN":
        side = pos["side"]
        # Ichimoku-only protective exit: close as soon as the 15m price loses
        # Kijun, Tenkan/Kijun direction breaks, or higher-timeframe confirmation fails.
        if side == "LONG":
            exit_reasons = []
            if price < tf15["kijun"]:
                exit_reasons.append("قیمت زیر کیجون ۱۵ دقیقه")
            if tf15["tenkan"] < tf15["kijun"]:
                exit_reasons.append("تنکان زیر کیجون ۱۵ دقیقه")
            if tf1h["status"] != "BULL" or tf4h["status"] != "BULL":
                exit_reasons.append("تأیید صعودی ۱ یا ۴ ساعته از بین رفته")
        else:
            exit_reasons = []
            if price > tf15["kijun"]:
                exit_reasons.append("قیمت بالای کیجون ۱۵ دقیقه")
            if tf15["tenkan"] > tf15["kijun"]:
                exit_reasons.append("تنکان بالای کیجون ۱۵ دقیقه")
            if tf1h["status"] != "BEAR" or tf4h["status"] != "BEAR":
                exit_reasons.append("تأیید نزولی ۱ یا ۴ ساعته از بین رفته")
        if exit_reasons:
            pnl = ((price / pos["entry"]) - 1.0) * 100.0
            if side == "SHORT":
                pnl = -pnl
            pos.update({"status": "CLOSED", "exit": round(price, 2),
                        "exit_time": analysis["candle_time"], "pnl_pct": round(pnl, 3),
                        "exit_reason": "؛ ".join(exit_reasons)})
            state["paper_position"] = pos
            return {"kind": "CLOSE", "side": side, "entry": pos["entry"],
                    "exit": round(price, 2), "pnl_pct": round(pnl, 3),
                    "reason": pos["exit_reason"]}
        return {"kind": "HOLD", "side": side, "entry": pos["entry"]}
    if signal in ("LONG", "SHORT"):
        pos = {"status": "OPEN", "side": signal, "entry": round(price, 2),
               "entry_time": analysis["candle_time"]}
        state["paper_position"] = pos
        return {"kind": "OPEN", "side": signal, "entry": round(price, 2)}
    return None


def signal_label(signal):
    return {"LONG": "🟢 بخر", "SHORT": "🔴 بفروش"}.get(signal, "⚪ صبر کن")


def make_report(price, analysis, position_event):
    lines = ["🐋 BTC | ایچیموکو | ۱۵ دقیقه",
             f"💰 قیمت: {price:,.2f} دلار",
             f"🎯 سیگنال نهایی: {signal_label(analysis['candidate'])}",
             f"📌 دلیل: {analysis['reason']}"]
    for tf in analysis["timeframes"]:
        lines.append(f"☁️ {tf['interval']}: {tf['status_fa']} | تنکان {tf['tenkan']:,.2f} | کیجون {tf['kijun']:,.2f}")
    if position_event:
        side = "خرید" if position_event["side"] == "LONG" else "فروش"
        if position_event["kind"] == "OPEN":
            lines.append(f"🟢 معامله فرضی {side}: ورود {position_event['entry']:,.2f}")
        elif position_event["kind"] == "CLOSE":
            result = "سود" if position_event["pnl_pct"] > 0 else "زیان" if position_event["pnl_pct"] < 0 else "سر‌به‌سر"
            lines.append(f"🔴 معامله را ببند | خروج {position_event['exit']:,.2f} | نتیجه فرضی {result}: {position_event['pnl_pct']:+.2f}%")
            lines.append(f"📌 علت خروج: {position_event.get('reason', 'شرط خروج ایچیموکو')}")
        else:
            lines.append(f"معامله فرضی {side} را نگه‌دار | ورود {position_event['entry']:,.2f}")
    return "\n".join(lines)


def telegram_send(message):
    if not BOT_TOKEN or not CHAT_ID:
        raise RuntimeError("توکن یا شناسه تلگرام تنظیم نشده است")
    payload = {"chat_id": CHAT_ID, "text": message,
               "disable_web_page_preview": True}
    response = SESSION.post(f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage",
                            json=payload, timeout=20)
    response.raise_for_status()
    data = response.json()
    if not data.get("ok"):
        raise RuntimeError(f"ارسال تلگرام ناموفق: {data.get('description')}")
    log(f"Telegram send success: message_id={(data.get('result') or {}).get('message_id')}")


def main():
    mode = os.getenv("ICHIMOKU_MODE", "BUY").strip().upper()
    if mode not in ("BUY", "SELL"):
        raise RuntimeError("ICHIMOKU_MODE must be BUY or SELL")
    log(f"Starting Ichimoku {mode} analyzer — refresh every 5 minutes")
    _, price = get_market()
    analysis = analyze_ichimoku(price)
    wanted = "LONG" if mode == "BUY" else "SHORT"
    is_time = analysis["candidate"] == wanted
    title = "🟢 بررسی فرصت خرید BTC" if mode == "BUY" else "🔴 بررسی فرصت فروش BTC"
    verdict = ("✅ الان وقت خرید است" if is_time else "⏳ الان وقت خرید نیست") if mode == "BUY" else ("✅ الان وقت فروش است" if is_time else "⏳ الان وقت فروش نیست")
    lines = [title, f"💰 قیمت لحظه‌ای: {price:,.2f} دلار", f"🎯 نتیجه: {verdict}", f"📌 دلیل: {analysis['reason']}"]
    for tf in analysis["timeframes"]:
        candle_utc = datetime.fromtimestamp(
            tf["candle_time"] / 1000, tz=timezone.utc
        ).strftime("%Y-%m-%d %H:%M UTC")
        lines.append(
            f"☁️ {tf['interval']}: {tf['status_fa']} | "
            f"تنکان {tf['tenkan']:,.2f} | کیجون {tf['kijun']:,.2f}"
        )
        lines.append(f"🕒 آخرین کندل بسته‌شده: {candle_utc}")
    report = "\\n".join(lines)
    log("\\n" + report + "\\n")
    telegram_send(report)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        log(f"FATAL: {exc}")
        raise
