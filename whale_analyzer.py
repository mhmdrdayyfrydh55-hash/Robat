"""
🐋 Bitcoin Whale Analyzer Bot (v5 - Final)
==========================================
- کیبورد معمولی پایین صفحه (Reply Keyboard)
- ۳ درخواست هوشمندانه به CoinGecko (بدون rate limit)
- Netflow با وزن در تحلیل
- کامندها + دکمه‌ها هر دو فعال

نصب:
    pip install -r requirements.txt

اجرا:
    python bot.py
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
CG_MARKET = "https://api.coingecko.com/api/v3/coins/bitcoin/market_chart"

# هر تایم‌فریم: (برچسب, روز داده, ضریب تجمیع)
TIMEFRAMES = {
    "5m":  ("۵ دقیقه",  1,  1),
    "15m": ("۱۵ دقیقه", 1,  3),
    "30m": ("۳۰ دقیقه", 1,  6),
    "1h":  ("۱ ساعته",  7,  1),
    "4h":  ("۴ ساعته",  7,  4),
    "1d":  ("روزانه",   90, 1),
}

NETFLOW_WEIGHT = {"5m": 0, "15m": 0, "30m": 0, "1h": 1, "4h": 2, "1d": 3}

# نگاشت متن دکمه به کلید تایم‌فریم
TEXT_TO_TF = {
    "۵ دقیقه": "5m", "۱۵ دقیقه": "15m", "۳۰ دقیقه": "30m",
    "۱ ساعته": "1h", "۴ ساعته": "4h", "روزانه": "1d",
    "📊 همه تایم‌فریم‌ها": "all",
    "ℹ️ راهنما": "help",
}

# نگاشت کامند به کلید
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
        is_persistent=True,
    )


# ==========================================================
# ۳. دریافت داده
# ==========================================================
def fetch_market(days, retries=4):
    for attempt in range(retries):
        try:
            r = requests.get(
                CG_MARKET,
                params={"vs_currency": "usd", "days": days},
                timeout=25,
            )
            if r.status_code == 429:
                wait = 15 * (attempt + 1)
                print(f"⏸️ Rate limit — {wait}s صبر...")
                time.sleep(wait)
                continue
            r.raise_for_status()
            d = r.json()
            prices = [p[1] for p in d["prices"]]
            volumes = [v[1] for v in d["total_volumes"]]
            if prices:
                return prices, volumes
        except Exception as e:
            print(f"❌ CoinGecko (attempt {attempt+1}): {e}")
            time.sleep(5)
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
        print(f"❌ netflow: {e}")
    return None


# ==========================================================
# ۴. موتور تحلیل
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
    half = len(closes) // 2
    recent_change = (closes[-1] - closes[half]) / closes[half] * 100
    period_change = (closes[-1] - closes[0]) / closes[0] * 100

    avg_v = float(np.mean(volumes)) if volumes else 1.0
    spikes = sum(1 for v in volumes[-10:] if v > 2.5 * avg_v)

    bull, bear = 0, 0
    signals = []

    # ---- RSI ----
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

    # ---- کندل‌های پرحجم ----
    if spikes >= 2 and recent_change < -0.5:
        bull += 2; signals.append("🟢 حجم بالا + افت قیمت → جذب نهنگ")
    elif spikes >= 2 and recent_change > 0.5:
        bear += 2; signals.append("🔴 حجم بالا + رشد قیمت → توزیع")

    # ---- Netflow ----
    if netflow is not None and tf_key:
        w = NETFLOW_WEIGHT.get(tf_key, 0)
        if w > 0:
            if netflow <= -500:
                bull += w * 2
                signals.append(f"🟢 Netflow={netflow:.0f} BTC (خروج قوی از صرافی)")
            elif netflow <= -100:
                bull += w
                signals.append(f"🟢 Netflow={netflow:.0f} BTC (خروج از صرافی)")
            elif netflow >= 500:
                bear += w * 2
                signals.append(f"🔴 Netflow={netflow:.0f} BTC (ورود قوی به صرافی)")
            elif netflow >= 100:
                bear += w
                signals.append(f"🔴 Netflow={netflow:.0f} BTC (ورود به صرافی)")

    # ---- صدور حکم ----
    diff = bull - bear
    if diff >= 4:    verdict = "🟢🟢 انباشت قوی"
    elif diff >= 1:  verdict = "🟢 انباشت ملایم"
    elif diff == 0:  verdict = "⚪ خنثی"
    elif diff >= -2: verdict = "🔴 توزیع ملایم"
    else:            verdict = "🔴🔴 توزیع قوی"

    return {
        "price": closes[-1], "change": period_change,
        "recent_change": recent_change, "rsi": rsi,
        "spikes": spikes, "verdict": verdict,
        "signals": signals, "bull": bull, "bear": bear,
    }


# ==========================================================
# ۵. گزارش‌ها
# ==========================================================
def fmt_netflow(nf):
    if nf is None:
        return ""
    e = "🟢" if nf < 0 else ("🔴" if nf > 0 else "⚪")
    return f"📥 Netflow روزانه: <b>{nf:,.0f} BTC</b> {e}"


def report_one(label, a, netflow=None):
    L = [
        f"🐋 <b>تحلیل {label}</b>",
        f"⏰ {datetime.now().strftime('%H:%M:%S')}",
        "─" * 28,
        f"💰 قیمت: <b>${a['price']:,.0f}</b>",
        f"📊 تغییر اخیر: {a['recent_change']:+.2f}%",
        f"📊 تغییر دوره: {a['change']:+.2f}%",
        f"📉 RSI: <b>{a['rsi']:.1f}</b>",
        f"🐋 کندل‌های پرحجم: <b>{a['spikes']}</b>",
    ]
    nf = fmt_netflow(netflow)
    if nf:
        L.append(nf)
    L += [
        "─" * 28,
        f"<b>حکم: {a['verdict']}</b>",
        f"<i>آرا: 🟢 {a['bull']} | 🔴 {a['bear']}</i>",
    ]
    if a["signals"]:
        L.append("\n<b>سیگنال‌ها:</b>")
        for s in a["signals"]:
            L.append(f"  • {s}")
    return "\n".join(L)


def report_all(results, netflow=None, errors=None):
    L = [
        "🐋 <b>تحلیل همه تایم‌فریم‌ها</b>",
        f"⏰ {datetime.now().strftime('%H:%M:%S')}",
        "─" * 28,
    ]
    nf = fmt_netflow(netflow)
    if nf:
        L += [nf, "─" * 28]

    for k, (label, _, _) in TIMEFRAMES.items():
        if k in results:
            r = results[k]
            L.append(
                f"<b>{label}:</b> {r['verdict']} | "
                f"RSI={r['rsi']:.0f} | اخیر {r['recent_change']:+.1f}%"
            )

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

    L += [
        "─" * 28,
        f"<b>حکم کلی: {overall}</b>",
        f"<i>مجموع آرا: 🟢 {tb} | 🔴 {te}</i>",
    ]
    if errors:
        L.append(f"\n⚠️ <i>ناموفق: {', '.join(errors)}</i>")
    return "\n".join(L)


# ==========================================================
# ۶. منطق اجرا
# ==========================================================
async def run_one(update, key):
    label, days, agg = TIMEFRAMES[key]
    loading = await update.message.reply_text(
        f"⏳ در حال تحلیل {label}...", reply_markup=main_kb()
    )
    p, v = fetch_market(days)
    if not p:
        await loading.edit_text(
            f"❌ خطا در دریافت داده برای {label}\n"
            f"💡 چند لحظه صبر کن و دوباره تلاش کن.",
            reply_markup=main_kb(),
        )
        return

    pc = aggregate(p, agg, "mean")
    vc = aggregate(v, agg, "sum")
    nf = get_netflow()
    a = analyze(pc, vc, netflow=nf, tf_key=key)
    if not a:
        await loading.edit_text(
            f"❌ داده کافی نیست ({len(p)} کندل)", reply_markup=main_kb()
        )
        return

    await loading.edit_text(
        report_one(label, a, nf), reply_markup=main_kb(), parse_mode="HTML"
    )


async def run_all(update):
    loading = await update.message.reply_text(
        "⏳ در حال تحلیل همه تایم‌فریم‌ها (حدود ۳۰ ثانیه)...",
        reply_markup=main_kb(),
    )
    nf = get_netflow()
    results = {}
    errors = []

    # گروه ۱: days=1 → 5m, 15m, 30m
    p1, v1 = fetch_market(1)
    if p1 and len(p1) >= 15:
        for k, factor in [("5m", 1), ("15m", 3), ("30m", 6)]:
            a = analyze(
                aggregate(p1, factor, "mean"),
                aggregate(v1, factor, "sum"),
                netflow=nf, tf_key=k,
            )
            if a:
                results[k] = a
            else:
                errors.append(TIMEFRAMES[k][0])
    else:
        errors += ["۵ دقیقه", "۱۵ دقیقه", "۳۰ دقیقه"]

    time.sleep(6)

    # گروه ۲: days=7 → 1h, 4h
    p2, v2 = fetch_market(7)
    if p2 and len(p2) >= 15:
        for k, factor in [("1h", 1), ("4h", 4)]:
            a = analyze(
                aggregate(p2, factor, "mean"),
                aggregate(v2, factor, "sum"),
                netflow=nf, tf_key=k,
            )
            if a:
                results[k] = a
            else:
                errors.append(TIMEFRAMES[k][0])
    else:
        errors += ["۱ ساعته", "۴ ساعته"]

    time.sleep(6)

    # گروه ۳: days=90 → 1d
    p3, v3 = fetch_market(90)
    if p3 and len(p3) >= 15:
        a = analyze(p3, v3, netflow=nf, tf_key="1d")
        if a:
            results["1d"] = a
        else:
            errors.append("روزانه")
    else:
        errors.append("روزانه")

    await loading.edit_text(
        report_all(results, nf, errors),
        reply_markup=main_kb(), parse_mode="HTML",
    )


# ==========================================================
# ۷. هندلرها
# ==========================================================
async def cmd_start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "🐋 <b>ربات تحلیل نهنگ‌های بیت‌کوین</b>\n\n"
        "از دکمه‌های پایین صفحه یک تایم‌فریم انتخاب کن:",
        reply_markup=main_kb(), parse_mode="HTML",
    )


async def cmd_help(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "ℹ️ <b>راهنما</b>\n\n"
        "<b>دکمه‌های پایین صفحه:</b>\n"
        "• ۵ / ۱۵ / ۳۰ دقیقه — تحلیل کوتاه‌مدت\n"
        "• ۱ / ۴ ساعته — تحلیل میان‌مدت\n"
        "• روزانه — تحلیل بلندمدت + Netflow\n"
        "• 📊 همه — مقایسه همه تایم‌فریم‌ها\n\n"
        "<b>کامندها:</b>\n"
        "/start — شروع\n"
        "/help — همین پیام\n"
        "/all — همه تایم‌فریم‌ها\n"
        "/tf5m /tf15m /tf30m — دقیقه‌ای\n"
        "/tf1h /tf4h /tf1d — ساعتی و روزانه\n\n"
        "<b>حکم‌ها:</b>\n"
        "🟢 انباشت = بزرگان در حال خرید\n"
        "🔴 توزیع = بزرگان در حال فروش\n"
        "⚪ خنثی = بدون جهت واضح",
        reply_markup=main_kb(), parse_mode="HTML",
    )


async def on_text(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    text = update.message.text.strip()
    key = TEXT_TO_TF.get(text)
    if not key:
        await update.message.reply_text(
            "❓ دکمه‌های پایین صفحه رو استفاده کن یا /help رو بزن.",
            reply_markup=main_kb(),
        )
        return

    if key == "help":
        await cmd_help(update, ctx)
    elif key == "all":
        await run_all(update)
    elif key in TIMEFRAMES:
        await run_one(update, key)


async def cmd_all(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await run_all(update)


def make_cmd_handler(tf_key):
    async def handler(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
        await run_one(update, tf_key)
    return handler


# ==========================================================
# ۸. اجرا
# ==========================================================
def main():
    if not BOT_TOKEN:
        print("❌ TELEGRAM_BOT_TOKEN تنظیم نشده.")
        return

    app = Application.builder().token(BOT_TOKEN).build()

    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("help", cmd_help))
    app.add_handler(CommandHandler("all", cmd_all))

    for cmd, tf_key in CMD_TO_TF.items():
        app.add_handler(CommandHandler(cmd, make_cmd_handler(tf_key)))

    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text))

    print("🚀 ربات روشن است — Ctrl+C برای توقف")
    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
