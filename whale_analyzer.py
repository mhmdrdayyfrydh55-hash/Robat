"""
🐋 Bitcoin Whale Analyzer Bot (v11 - OKX Index Final)
=====================================================
- استفاده از دیتای شاخص (Index) صرافی OKX (ترکیبی از چندین صرافی بزرگ)
- بسیار نزدیک به دیتای CoinGecko
- استفاده از Webhook (کاملاً ۲۴ ساعته و پایدار روی Render)
"""

import os
import time
import requests
import numpy as np
from datetime import datetime

from dotenv import load_dotenv
load_dotenv()

from telegram import Update, ReplyKeyboardMarkup
from telegram.ext import (
    Application, CommandHandler, MessageHandler, filters, ContextTypes
)

# ==========================================================
# ۱. تنظیمات
# ==========================================================
BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
KOTE_API_KEY = os.environ.get("KOTE_API_KEY", "")
RENDER_URL = "https://robat-mu2o.onrender.com"

# تغییر به API شاخص OKX (میانگین چند صرافی)
OKX_INDEX_URL = "https://www.okx.com/api/v5/market/index-candles"

TIMEFRAMES = {
    "5m":  "۵ دقیقه",
    "15m": "۱۵ دقیقه",
    "30m": "۳۰ دقیقه",
    "1h":  "۱ ساعته",
    "4h":  "۴ ساعته",
    "1d":  "روزانه",
}

# نگاشت تایم‌فریم‌ها به فرمت OKX
OKX_BARS = {
    "5m": "5m", "15m": "15m", "30m": "30m",
    "1h": "1H", "4h": "4H", "1d": "1D"
}

RECENT_CANDLES = {"5m": 12, "15m": 8, "30m": 6, "1h": 12, "4h": 6, "1d": 7}
RECENT_LABEL = {
    "5m": "۱ ساعت", "15m": "۲ ساعت", "30m": "۳ ساعت",
    "1h": "۱۲ ساعت", "4h": "۲۴ ساعت", "1d": "۷ روز",
}
NETFLOW_WEIGHT = {"5m": 0, "15m": 0, "30m": 0, "1h": 1, "4h": 2, "1d": 3}

TEXT_TO_TF = {
    "۵ دقیقه": "5m", "۱۵ دقیقه": "15m", "۳۰ دقیقه": "30m",
    "۱ ساعته": "1h", "۴ ساعته": "4h", "روزانه": "1d",
    "📊 همه تایم‌فریم‌ها": "all",
    "ℹ️ راهنما": "help",
}

# ==========================================================
# ۲. کیبورد و دریافت داده
# ==========================================================
def main_kb():
    return ReplyKeyboardMarkup(
        [
            ["۵ دقیقه", "۱۵ دقیقه"],
            ["۳۰ دقیقه", "۱ ساعته"],
            ["۴ ساعته", "روزانه"],
            ["📊 همه تایم‌فریم‌ها", "ℹ️ راهنما"],
        ],
        resize_keyboard=True,
    )

def fetch_klines(tf_key):
    try:
        bar = OKX_BARS.get(tf_key, "1H")
        r = requests.get(OKX_INDEX_URL, params={
            "instId": "BTC-USDT", "bar": bar, "limit": 100
        }, timeout=10)
        r.raise_for_status()
        data = r.json()
        
        if data.get("code") != "0":
            print(f"❌ OKX Index error ({tf_key}): {data.get('msg')}")
            return None
            
        # داده‌های OKX از جدید به قدیم هستن، باید برعکس بشن
        return list(reversed(data["data"]))
    except Exception as e:
        print(f"❌ OKX Index exception ({tf_key}): {e}")
        return None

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

def compute_rsi(closes, period=14):
    if len(closes) < period + 1: return 50.0
    arr = np.array(closes, dtype=float)
    d = np.diff(arr)
    g = np.where(d > 0, d, 0)
    l = np.where(d < 0, -d, 0)
    ag, al = g[-period:].mean(), l[-period:].mean()
    if al == 0: return 100.0
    return 100 - 100 / (1 + ag / al)

# ==========================================================
# ۳. تحلیل
# ==========================================================
def analyze(klines, netflow=None, tf_key=None):
    if not klines or len(klines) < 20: return None
    
    # ایندکس‌های OKX: 0:ts, 1:open, 2:high, 3:low, 4:close, 5:vol
    closes = [float(k[4]) for k in klines]
    volumes = [float(k[5]) for k in klines]
    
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
        bear += 3
        signals.append(f"🚨 RSI={rsi:.0f} | بازار داغ! نهنگ‌ها احتمالاً در حال توزیع (فروش) هستند.")
    elif rsi > 70:
        bear += 1
        signals.append(f"⚠️ RSI={rsi:.0f} | نزدیک اشباع خرید.")
    elif rsi < 30 and not is_uptrend:
        bull += 3
        signals.append(f"🟢 RSI={rsi:.0f} | بازار ترسیده! نهنگ‌ها در حال انباشت (خرید) هستند.")
    elif rsi < 40:
        bull += 1
        signals.append(f"🟢 RSI={rsi:.0f} | نزدیک اشباع فروش.")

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

    return {
        "price": closes[-1], "change": period_change, "recent_change": recent_change,
        "rsi": rsi, "spikes": spikes, "verdict": verdict, "signals": signals,
        "bull": bull, "bear": bear,
    }

# ==========================================================
# ۴. گزارش‌ها
# ==========================================================
def report_one(label, a, netflow=None, tf_key=None):
    recent_lbl = RECENT_LABEL.get(tf_key, "اخیر")
    L = [
        f"🐋 <b>تحلیل {label}</b>", f"⏰ {datetime.now().strftime('%H:%M:%S')}",
        "─" * 28, f"💰 قیمت: <b>${a['price']:,.0f}</b>",
        f"📊 تغییر {recent_lbl}: <b>{a['recent_change']:+.2f}%</b>",
        f"📊 تغییر کل دوره: {a['change']:+.2f}%",
        f"📉 RSI: <b>{a['rsi']:.1f}</b>", f"🐋 کندل‌های پرحجم: <b>{a['spikes']}</b>",
    ]
    if netflow is not None:
        e = "🟢" if netflow < 0 else "🔴"
        L.append(f"📥 Netflow روزانه: <b>{netflow:,.0f} BTC</b> {e}")
    L += ["─" * 28, f"<b>حکم: {a['verdict']}</b>", f"<i>آرا: 🟢 {a['bull']} | 🔴 {a['bear']}</i>"]
    if a["signals"]:
        L.append("\n<b>سیگنال‌ها:</b>")
        for s in a["signals"]: L.append(f"  • {s}")
    return "\n".join(L)

def report_all(results, netflow=None):
    L = ["🐋 <b>تحلیل همه تایم‌فریم‌ها</b>", f"⏰ {datetime.now().strftime('%H:%M:%S')}", "─" * 28]
    if netflow is not None:
        e = "🟢" if netflow < 0 else "🔴"
        L += [f"📥 Netflow روزانه: <b>{netflow:,.0f} BTC</b> {e}", "─" * 28]
    for k, label in TIMEFRAMES.items():
        if k in results:
            r = results[k]
            L.append(f"<b>{label}:</b> {r['verdict']} | RSI={r['rsi']:.0f} | {RECENT_LABEL[k]} {r['recent_change']:+.1f}%")
    if not results:
        L.append("❌ داده‌ای دریافت نشد")
        return "\n".join(L)
    
    tb = sum(r["bull"] for r in results.values())
    te = sum(r["bear"] for r in results.values())
    d = tb - te
    if d >= 5: overall = "🟢🟢 انباشت قوی"
    elif d >= 2: overall = "🟢 انباشت ملایم"
    elif d >= -1: overall = "⚪ خنثی"
    elif d >= -4: overall = "🔴 توزیع ملایم"
    else: overall = "🔴🔴 توزیع قوی"
    L += ["─" * 28, f"<b>حکم کلی: {overall}</b>", f"<i>مجموع آرا: 🟢 {tb} | 🔴 {te}</i>"]
    return "\n".join(L)

# ==========================================================
# ۵. اجرای تحلیل
# ==========================================================
async def run_one(update, key):
    loading = await update.message.reply_text(f"⏳ در حال تحلیل {TIMEFRAMES[key]}...")
    try:
        klines = fetch_klines(key)
        if not klines:
            await loading.edit_text("❌ خطا در دریافت داده از OKX")
            return
        nf = get_netflow()
        a = analyze(klines, netflow=nf, tf_key=key)
        if not a:
            await loading.edit_text("❌ داده کافی نیست")
            return
        await loading.edit_text(report_one(TIMEFRAMES[key], a, nf, tf_key=key), parse_mode="HTML")
    except Exception as e:
        print(f"❌ run_one: {e}")
        await loading.edit_text("❌ خطای داخلی ربات")

async def run_all(update):
    loading = await update.message.reply_text("⏳ تحلیل همه تایم‌فریم‌ها...")
    try:
        nf = get_netflow()
        results = {}
        for k in TIMEFRAMES.keys():
            klines = fetch_klines(k)
            if klines:
                a = analyze(klines, nf, k)
                if a: results[k] = a
            time.sleep(0.5) # جلوگیری از بلاک شدن
        await loading.edit_text(report_all(results, nf), parse_mode="HTML")
    except Exception as e:
        print(f"❌ run_all: {e}")

# ==========================================================
# ۶. هندلرها
# ==========================================================
async def cmd_start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("🐋 <b>ربات تحلیل نهنگ‌ها</b>\n\nیک تایم‌فریم انتخاب کن:", reply_markup=main_kb(), parse_mode="HTML")

async def on_text(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    key = TEXT_TO_TF.get(update.message.text.strip())
    if not key:
        await update.message.reply_text("❓ از دکمه‌های پایین استفاده کن.", reply_markup=main_kb())
        return
    if key == "help":
        await update.message.reply_text("ℹ️ دکمه‌ها را بزنید تا تحلیل انجام شود.", reply_markup=main_kb())
    elif key == "all":
        await run_all(update)
    elif key in TIMEFRAMES:
        await run_one(update, key)

# ==========================================================
# ۷. اجرای Webhook
# ==========================================================
def main():
    if not BOT_TOKEN: return
    PORT = int(os.environ.get("PORT", 8080))
    print(f"🚀 راه‌اندازی Webhook روی پورت {PORT}...")

    # پاک کردن وب‌هوک قبلی
    requests.get(f"https://api.telegram.org/bot{BOT_TOKEN}/deleteWebhook?drop_pending_updates=true")

    app = Application.builder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text))

    app.run_webhook(
        listen="0.0.0.0",
        port=PORT,
        url_path=BOT_TOKEN,
        webhook_url=f"{RENDER_URL}/{BOT_TOKEN}",
        drop_pending_updates=True
    )

if __name__ == "__main__":
    main()
