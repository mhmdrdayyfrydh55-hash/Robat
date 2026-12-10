"""
🐋 Bitcoin Whale Analyzer (One-Shot Script)
===========================================
- استفاده از CoinGecko (دیتای دقیق کل بازار)
- بدون دکمه، بدون وب‌هوک
- هر بار که اجرا شود، یک گزارش کامل می‌فرستد و تمام می‌شود
"""

import os
import time
import requests
import numpy as np
from datetime import datetime

from dotenv import load_dotenv
load_dotenv()

# ==========================================================
# ۱. تنظیمات
# ==========================================================
BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "")
KOTE_API_KEY = os.environ.get("KOTE_API_KEY", "")
CG_MARKET = "https://api.coingecko.com/api/v3/coins/bitcoin/market_chart"

TIMEFRAMES = {
    "5m":  ("۵ دقیقه",  1,  1),
    "15m": ("۱۵ دقیقه", 1,  3),
    "30m": ("۳۰ دقیقه", 1,  6),
    "1h":  ("۱ ساعته",  7,  1),
    "4h":  ("۴ ساعته",  7,  4),
    "1d":  ("روزانه",   90, 1),
}

NETFLOW_WEIGHT = {"5m": 0, "15m": 0, "30m": 0, "1h": 1, "4h": 2, "1d": 3}
RECENT_CANDLES = {"5m": 12, "15m": 8, "30m": 6, "1h": 12, "4h": 6, "1d": 7}
RECENT_LABEL = {
    "5m": "۱ ساعت", "15m": "۲ ساعت", "30m": "۳ ساعت",
    "1h": "۱۲ ساعت", "4h": "۲۴ ساعت", "1d": "۷ روز",
}

# ==========================================================
# ۲. توابع دریافت داده
# ==========================================================
def fetch_market(days):
    try:
        r = requests.get(CG_MARKET, params={"vs_currency": "usd", "days": days}, timeout=20)
        r.raise_for_status()
        d = r.json()
        return [p[1] for p in d["prices"]], [v[1] for v in d["total_volumes"]]
    except Exception as e:
        print(f"❌ CoinGecko error (days={days}): {e}")
        return None, None

def get_netflow():
    if not KOTE_API_KEY: return None
    try:
        from kotecharts import KoteCharts
        raw = KoteCharts(api_key=KOTE_API_KEY).latest("exchange-netflow")
        if isinstance(raw, dict):
            for k in ("exNetBtc", "netflow", "value"):
                if k in raw and isinstance(raw[k], (int, float)):
                    return raw[k]
        if isinstance(raw, (int, float)): return raw
    except Exception as e:
        print(f"❌ netflow: {e}")
    return None

# ==========================================================
# ۳. تحلیل
# ==========================================================
def aggregate(seq, factor, mode="mean"):
    if factor <= 1 or not seq: return seq
    n = len(seq) // factor * factor
    t = seq[:n]
    fn = np.mean if mode == "mean" else np.sum
    return [float(fn(t[i:i + factor])) for i in range(0, n, factor)]

def compute_rsi(closes, period=14):
    if len(closes) < period + 1: return 50.0
    arr = np.array(closes, dtype=float)
    d = np.diff(arr)
    g = np.where(d > 0, d, 0)
    l = np.where(d < 0, -d, 0)
    ag, al = g[-period:].mean(), l[-period:].mean()
    if al == 0: return 100.0
    return 100 - 100 / (1 + ag / al)

def analyze(prices, volumes, netflow=None, tf_key=None):
    if not prices or len(prices) < 20: return None
    closes = prices
    rsi = compute_rsi(closes)
    sma_20 = float(np.mean(closes[-20:]))
    is_uptrend = closes[-1] > sma_20

    n_recent = RECENT_CANDLES.get(tf_key, 10)
    idx = max(0, len(closes) - n_recent - 1)
    recent_change = (closes[-1] - closes[idx]) / closes[idx] * 100
    period_change = (closes[-1] - closes[0]) / closes[0] * 100

    avg_v = float(np.mean(volumes)) if volumes else 1.0
    spikes = sum(1 for v in volumes[-10:] if v > 2.5 * avg_v)

    bull, bear = 0, 0
    signals = []

    if rsi > 80 and is_uptrend:
        bear += 3; signals.append(f"🚨 RSI={rsi:.0f} | بازار داغ! نهنگ‌ها احتمالاً در حال توزیع (فروش) هستند.")
    elif rsi > 70:
        bear += 1; signals.append(f"⚠️ RSI={rsi:.0f} | نزدیک اشباع خرید.")
    elif rsi < 30 and not is_uptrend:
        bull += 3; signals.append(f"🟢 RSI={rsi:.0f} | بازار ترسیده! نهنگ‌ها در حال انباشت (خرید) هستند.")
    elif rsi < 40:
        bull += 1; signals.append(f"🟢 RSI={rsi:.0f} | نزدیک اشباع فروش.")

    if spikes >= 2 and recent_change > 1.0:
        bear += 2; signals.append("🔴 حجم بالا در رشد قیمت → احتمال تخلیه توسط نهنگ‌ها")
    elif spikes >= 2 and recent_change < -1.0:
        bull += 2; signals.append("🟢 حجم بالا در افت قیمت → احتمال جذب توسط نهنگ‌ها")

    if netflow is not None and tf_key:
        w = NETFLOW_WEIGHT.get(tf_key, 0)
        if w > 0:
            if netflow <= -500: bull += w * 2; signals.append(f"🟢 Netflow={netflow:.0f} BTC (خروج قوی)")
            elif netflow <= -100: bull += w; signals.append(f"🟢 Netflow={netflow:.0f} BTC (خروج)")
            elif netflow >= 500: bear += w * 2; signals.append(f"🔴 Netflow={netflow:.0f} BTC (ورود قوی)")
            elif netflow >= 100: bear += w; signals.append(f"🔴 Netflow={netflow:.0f} BTC (ورود)")

    diff = bull - bear
    if diff >= 3: verdict = "🟢🟢 انباشت قوی (فرصت خرید)"
    elif diff >= 1: verdict = "🟢 انباشت ملایم"
    elif diff == 0: verdict = "⚪ خنثی"
    elif diff >= -2: verdict = "🔴 توزیع ملایم"
    else: verdict = "🚨🚨 توزیع شدید (خطر ریزش)"

    return {"price": closes[-1], "rsi": rsi, "recent_change": recent_change, "verdict": verdict, "bull": bull, "bear": bear}

# ==========================================================
# ۴. ساخت گزارش
# ==========================================================
def build_report():
    nf = get_netflow()
    results = {}

    # ۱. دیتای کوتاه‌مدت (5m, 15m, 30m) از days=1
    p, v = fetch_market(1)
    if p:
        for k, f in [("5m", 1), ("15m", 3), ("30m", 6)]:
            a = analyze(aggregate(p, f, "mean"), aggregate(v, f, "sum"), nf, k)
            if a: results[k] = a
    time.sleep(2)

    # ۲. دیتای میان‌مدت (1h, 4h) از days=7
    p, v = fetch_market(7)
    if p:
        for k, f in [("1h", 1), ("4h", 4)]:
            a = analyze(aggregate(p, f, "mean"), aggregate(v, f, "sum"), nf, k)
            if a: results[k] = a
    time.sleep(2)

    # ۳. دیتای بلندمدت (1d) از days=90
    p, v = fetch_market(90)
    if p:
        a = analyze(p, v, nf, "1d")
        if a: results["1d"] = a

    # ساخت متن
    L = ["🐋 <b>گزارش تحلیل نهنگ‌های بیت‌کوین</b>", f"⏰ {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}", "─" * 28]
    if nf is not None:
        e = "🟢" if nf < 0 else "🔴"
        L += [f"📥 Netflow روزانه: <b>{nf:,.0f} BTC</b> {e}", "─" * 28]
    
    for k, (label, _, _) in TIMEFRAMES.items():
        if k in results:
            r = results[k]
            L.append(f"<b>{label}:</b> {r['verdict']} | RSI={r['rsi']:.0f} | {RECENT_LABEL[k]} {r['recent_change']:+.1f}%")

    if results:
        tb = sum(r["bull"] for r in results.values())
        te = sum(r["bear"] for r in results.values())
        d = tb - te
        if d >= 5: overall = "🟢🟢 انباشت قوی"
        elif d >= 2: overall = "🟢 انباشت ملایم"
        elif d >= -1: overall = "⚪ خنثی"
        elif d >= -4: overall = "🔴 توزیع ملایم"
        else: overall = "🔴🔴 توزیع قوی"
        L += ["─" * 28, f"<b>حکم کلی: {overall}</b>", f"<i>مجموع آرا: 🟢 {tb} | 🔴 {te}</i>"]
    else:
        L.append("❌ داده‌ای دریافت نشد.")

    return "\n".join(L)

# ==========================================================
# ۵. ارسال به تلگرام و اجرا
# ==========================================================
def send_telegram(text):
    if not BOT_TOKEN or not CHAT_ID:
        print("❌ توکن یا Chat ID تنظیم نشده.")
        return
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    try:
        r = requests.post(url, json={"chat_id": CHAT_ID, "text": text, "parse_mode": "HTML"}, timeout=15)
        if r.status_code == 200:
            print("✅ گزارش با موفقیت ارسال شد.")
        else:
            print(f"❌ خطای تلگرام: {r.text}")
    except Exception as e:
        print(f"❌ خطا در ارسال: {e}")

if __name__ == "__main__":
    print("⏳ در حال دریافت داده و تحلیل...")
    report = build_report()
    send_telegram(report)
