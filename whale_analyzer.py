"""
🐋 Bitcoin Whale Analyzer Bot (v7 - Render Web Service Edition)
===============================================================
- دارای دکمه‌های شیشه‌ای پایین صفحه
- دارای وب‌سرور فیک برای جلوگیری از خطای No open ports در رندر
- سیستم روشن شدن مجدد خودکار در صورت قطعی
"""

import asyncio
import os
import time
import requests
import numpy as np
from datetime import datetime

# برای وب‌سرور فیک رندر
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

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
CG_MARKET = "https://api.coingecko.com/api/v3/coins/bitcoin/market_chart"

_cache = {}
CACHE_TTL = 120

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

TEXT_TO_TF = {
    "۵ دقیقه": "5m", "۱۵ دقیقه": "15m", "۳۰ دقیقه": "30m",
    "۱ ساعته": "1h", "۴ ساعته": "4h", "روزانه": "1d",
    "📊 همه تایم‌فریم‌ها": "all",
    "ℹ️ راهنما": "help",
}
CMD_TO_TF = {
    "tf5m": "5m", "tf15m": "15m", "tf30m": "30m",
    "tf1h": "1h", "tf4h": "4h", "tf1d": "1d",
}

# ==========================================================
# ۲. کیبورد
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

# ==========================================================
# ۳. دریافت داده
# ==========================================================
def fetch_market(days, retries=3):
    now = time.time()
    cached = _cache.get(days)
    if cached and now - cached[0] < CACHE_TTL:
        return cached[1], cached[2]

    for attempt in range(retries):
        try:
            r = requests.get(
                CG_MARKET,
                params={"vs_currency": "usd", "days": days},
                timeout=20,
            )
            if r.status_code == 429:
                if cached:
                    return cached[1], cached[2]
                time.sleep(10 * (attempt + 1))
                continue
            r.raise_for_status()
            d = r.json()
            prices = [p[1] for p in d["prices"]]
            volumes = [v[1] for v in d["total_volumes"]]
            if prices:
                _cache[days] = (now, prices, volumes)
                return prices, volumes
        except Exception as e:
            print(f"❌ cg: {e}")
            time.sleep(3)

    if cached:
        return cached[1], cached[2]
    return None, None


def get_netflow():
    if not KOTE_API_KEY:
        return None
    try:
        from kotecharts import KoteCharts
        raw = KoteCharts(api_key=KOTE_API_KEY).latest("exchange-netflow")
        if isinstance(raw, dict):
            for k in ("exNetBtc", "netflow", "value"):
                if k in raw and isinstance(raw[k], (int, float)):
                    return raw[k]
        if isinstance(raw, (int, float)):
            return raw
    except Exception as e:
        print(f"❌ nf: {e}")
    return None

# ==========================================================
# ۴. تحلیل
# ==========================================================
def aggregate(seq, factor, mode="mean"):
    if factor <= 1 or not seq:
        return seq
    n = len(seq) // factor * factor
    t = seq[:n]
    fn = np.mean if mode == "mean" else np.sum
    return [float(fn(t[i:i + factor])) for i in range(0, n, factor)]


def compute_rsi(closes, period=14):
    if len(closes) < period + 1:
        return 50.0
    arr = np.array(closes, dtype=float)
    d = np.diff(arr)
    g = np.where(d > 0, d, 0)
    l = np.where(d < 0, -d, 0)
    ag, al = g[-period:].mean(), l[-period:].mean()
    if al == 0:
        return 100.0
    return 100 - 100 / (1 + ag / al)


def analyze(prices, volumes, netflow=None, tf_key=None):
    if not prices or len(prices) < 15:
        return None

    closes = prices
    rsi = compute_rsi(closes)

    n_recent = RECENT_CANDLES.get(tf_key, 10)
    idx = max(0, len(closes) - n_recent - 1)
    recent_change = (closes[-1] - closes[idx]) / closes[idx] * 100
    period_change = (closes[-1] - closes[0]) / closes[0] * 100

    avg_v = float(np.mean(volumes)) if volumes else 1.0
    spikes = sum(1 for v in volumes[-10:] if v > 2.5 * avg_v)

    bull, bear = 0, 0
    signals = []

    if rsi < 30:
        bull += 2; signals.append(f"🟢 RSI={rsi:.0f} اشباع فروش")
    elif rsi < 40:
        bull += 1; signals.append(f"🟢 RSI={rsi:.0f} نزدیک اشباع فروش")
    elif rsi > 80:
        bear += 2; signals.append(f"🔴 RSI={rsi:.0f} اشباع خرید شدید")
    elif rsi > 70:
        bear += 2; signals.append(f"🔴 RSI={rsi:.0f} اشباع خرید")
    elif rsi > 60:
        bear += 1; signals.append(f"🔴 RSI={rsi:.0f} نزدیک اشباع خرید")

    if spikes >= 2 and recent_change < -0.5:
        bull += 2; signals.append("🟢 حجم بالا + افت → جذب نهنگ")
    elif spikes >= 2 and recent_change > 0.5:
        bear += 2; signals.append("🔴 حجم بالا + رشد → توزیع")

    if netflow is not None and tf_key:
        w = NETFLOW_WEIGHT.get(tf_key, 0)
        if w > 0:
            if netflow <= -500:
                bull += w * 2; signals.append(f"🟢 Netflow={netflow:.0f} BTC (خروج قوی)")
            elif netflow <= -100:
                bull += w; signals.append(f"🟢 Netflow={netflow:.0f} BTC (خروج)")
            elif netflow >= 500:
                bear += w * 2; signals.append(f"🔴 Netflow={netflow:.0f} BTC (ورود قوی)")
            elif netflow >= 100:
                bear += w; signals.append(f"🔴 Netflow={netflow:.0f} BTC (ورود)")

    diff = bull - bear
    if diff >= 4:    verdict = "🟢🟢 انباشت قوی"
    elif diff >= 1:  verdict = "🟢 انباشت ملایم"
    elif diff == 0:  verdict = "⚪ خنثی"
    elif diff >= -2: verdict = "🔴 توزیع ملایم"
    else:            verdict = "🔴🔴 توزیع قوی"

    return {
        "price": closes[-1], "change": period_change, "recent_change": recent_change,
        "rsi": rsi, "spikes": spikes, "verdict": verdict, "signals": signals,
        "bull": bull, "bear": bear,
    }

# ==========================================================
# ۵. گزارش
# ==========================================================
def fmt_nf(nf):
    if nf is None: return ""
    e = "🟢" if nf < 0 else ("🔴" if nf > 0 else "⚪")
    return f"📥 Netflow روزانه: <b>{nf:,.0f} BTC</b> {e}"

def report_one(label, a, netflow=None, tf_key=None):
    recent_lbl = RECENT_LABEL.get(tf_key, "اخیر")
    L = [
        f"🐋 <b>تحلیل {label}</b>", f"⏰ {datetime.now().strftime('%H:%M:%S')}",
        "─" * 28, f"💰 قیمت: <b>${a['price']:,.0f}</b>",
        f"📊 تغییر {recent_lbl}: <b>{a['recent_change']:+.2f}%</b>",
        f"📊 تغییر کل دوره: {a['change']:+.2f}%",
        f"📉 RSI: <b>{a['rsi']:.1f}</b>", f"🐋 کندل‌های پرحجم: <b>{a['spikes']}</b>",
    ]
    nf = fmt_nf(netflow)
    if nf: L.append(nf)
    L += ["─" * 28, f"<b>حکم: {a['verdict']}</b>", f"<i>آرا: 🟢 {a['bull']} | 🔴 {a['bear']}</i>"]
    if a["signals"]:
        L.append("\n<b>سیگنال‌ها:</b>")
        for s in a["signals"]: L.append(f"  • {s}")
    return "\n".join(L)

def report_all(results, netflow=None, errors=None):
    L = ["🐋 <b>تحلیل همه تایم‌فریم‌ها</b>", f"⏰ {datetime.now().strftime('%H:%M:%S')}", "─" * 28]
    nf = fmt_nf(netflow)
    if nf: L += [nf, "─" * 28]
    for k, (label, _, _) in TIMEFRAMES.items():
        if k in results:
            r = results[k]
            L.append(f"<b>{label}:</b> {r['verdict']} | RSI={r['rsi']:.0f} | {RECENT_LABEL.get(k, 'اخیر')} {r['recent_change']:+.1f}%")
    if not results:
        L.append("❌ داده‌ای دریافت نشد")
        return "\n".join(L)
    tb = sum(r["bull"] for r in results.values())
    te = sum(r["bear"] for r in results.values())
    d = tb - te
    if d >= 5:    overall = "🟢🟢 انباشت قوی"
    elif d >= 2:  overall = "🟢 انباشت ملایم"
    elif d >= -1: overall = "⚪ خنثی"
    elif d >= -4: overall = "🔴 توزیع ملایم"
    else:         overall = "🔴🔴 توزیع قوی"
    L += ["─" * 28, f"<b>حکم کلی: {overall}</b>", f"<i>مجموع آرا: 🟢 {tb} | 🔴 {te}</i>"]
    if errors: L.append(f"\n⚠️ <i>ناموفق: {', '.join(errors)}</i>")
    return "\n".join(L)

# ==========================================================
# ۶. اجرای تحلیل
# ==========================================================
async def run_one(update, key):
    label, days, agg = TIMEFRAMES[key]
    loading = await update.message.reply_text(f"⏳ در حال تحلیل {label}...")
    try:
        p, v = await asyncio.to_thread(fetch_market, days)
        if not p:
            await loading.edit_text(f"❌ خطا در دریافت داده برای {label}")
            return
        pc = aggregate(p, agg, "mean")
        vc = aggregate(v, agg, "sum")
        nf = await asyncio.to_thread(get_netflow)
        a = analyze(pc, vc, netflow=nf, tf_key=key)
        if not a:
            await loading.edit_text("❌ داده کافی نیست")
            return
        await loading.edit_text(report_one(label, a, nf, tf_key=key), parse_mode="HTML")
    except Exception as e:
        print(f"❌ run_one: {e}")

async def run_all(update):
    loading = await update.message.reply_text("⏳ تحلیل همه تایم‌فریم‌ها (حدود ۱۵ ثانیه)...")
    try:
        nf = await asyncio.to_thread(get_netflow)
        results, errors = {}, []
        
        p, v = await asyncio.to_thread(fetch_market, 1)
        if p:
            for k, f in [("5m", 1), ("15m", 3), ("30m", 6)]:
                a = analyze(aggregate(p, f, "mean"), aggregate(v, f, "sum"), nf, k)
                if a: results[k] = a
                else: errors.append(TIMEFRAMES[k][0])
        else: errors += ["۵ دقیقه", "۱۵ دقیقه", "۳۰ دقیقه"]

        await asyncio.sleep(1)

        p, v = await asyncio.to_thread(fetch_market, 7)
        if p:
            for k, f in [("1h", 1), ("4h", 4)]:
                a = analyze(aggregate(p, f, "mean"), aggregate(v, f, "sum"), nf, k)
                if a: results[k] = a
                else: errors.append(TIMEFRAMES[k][0])
        else: errors += ["۱ ساعته", "۴ ساعته"]

        await asyncio.sleep(1)

        p, v = await asyncio.to_thread(fetch_market, 90)
        if p:
            a = analyze(p, v, nf, "1d")
            if a: results["1d"] = a
            else: errors.append("روزانه")
        else: errors.append("روزانه")

        await loading.edit_text(report_all(results, nf, errors), parse_mode="HTML")
    except Exception as e:
        print(f"❌ run_all: {e}")

# ==========================================================
# ۷. هندلرها
# ==========================================================
async def cmd_start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "🐋 <b>ربات تحلیل نهنگ‌های بیت‌کوین</b>\n\nاز دکمه‌های پایین یک تایم‌فریم انتخاب کن:",
        reply_markup=main_kb(), parse_mode="HTML",
    )

async def cmd_help(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "ℹ️ <b>راهنما</b>\n\n<b>دکمه‌ها:</b>\n• ۵/۱۵/۳۰ دقیقه — کوتاه‌مدت\n• ۱/۴ ساعته — میان‌مدت\n"
        "• روزانه — بلندمدت + Netflow\n• 📊 همه — مقایسه همه تایم‌فریم‌ها\n\n"
        "<b>حکم‌ها:</b>\n🟢 انباشت = خرید نهنگ‌ها\n🔴 توزیع = فروش نهنگ‌ها\n⚪ خنثی = بدون جهت",
        reply_markup=main_kb(), parse_mode="HTML",
    )

async def on_text(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    text = update.message.text.strip()
    key = TEXT_TO_TF.get(text)
    if not key:
        await update.message.reply_text("❓ از دکمه‌های پایین استفاده کن یا /help", reply_markup=main_kb())
        return
    if key == "help": await cmd_help(update, ctx)
    elif key == "all": await run_all(update)
    elif key in TIMEFRAMES: await run_one(update, key)

async def cmd_all(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await run_all(update)

def make_cmd(tf_key):
    async def handler(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
        await run_one(update, tf_key)
    return handler

# ==========================================================
# ۸. وب‌سرور فیک برای رندر (Web Service)
# ==========================================================
class DummyServer(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"Bot is alive and running!")

    def log_message(self, format, *args):
        pass # برای جلوگیری از پر شدن لاگ‌ها

def run_dummy_server():
    port = int(os.environ.get("PORT", 8080))
    server = HTTPServer(('0.0.0.0', port), DummyServer)
    server.serve_forever()

# ==========================================================
# ۹. Main (اجرای دائمی + وب‌سرور)
# ==========================================================
def main():
    if not BOT_TOKEN:
        print("❌ TELEGRAM_BOT_TOKEN تنظیم نشده.")
        return

    # ۱. روشن کردن وب‌سرور فیک تا رندر ربات رو نکشه
    print("🌐 روشن کردن وب‌سرور فیک برای رندر...")
    threading.Thread(target=run_dummy_server, daemon=True).start()

    # ۲. حلقه اجرای ربات تلگرام
    while True:
        try:
            print("🚀 ربات تلگرام روشن شد — منتظر پیام‌ها...")
            app = Application.builder().token(BOT_TOKEN).build()
            
            app.add_handler(CommandHandler("start", cmd_start))
            app.add_handler(CommandHandler("help", cmd_help))
            app.add_handler(CommandHandler("all", cmd_all))
            for cmd, tf_key in CMD_TO_TF.items():
                app.add_handler(CommandHandler(cmd, make_cmd(tf_key)))
            app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text))
            
            # اجرای ربات
            app.run_polling(drop_pending_updates=True)
            
        except KeyboardInterrupt:
            print("\n🛑 ربات دستی متوقف شد.")
            break
        except Exception as e:
            print(f"⚠️ ربات کرش کرد (دلیل: {e})")
            print("⏳ ۱۰ ثانیه صبر، سپس تلاش مجدد...")
            time.sleep(10)

if __name__ == "__main__":
    main()
