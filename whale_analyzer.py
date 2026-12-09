"""
🐋 Bitcoin Whale Analyzer Bot (v3 - Iran-friendly)
==================================================
ربات تلگرام تحلیل رفتار نهنگ‌های بیت‌کوین

منابع داده:
    - CoinGecko (قیمت و حجم) — بدون فیلتر
    - Kotecharts (Netflow صرافی) — اختیاری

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

from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import Application, CommandHandler, CallbackQueryHandler, ContextTypes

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
    "1h":  ("۱ ساعته",  2,  1),
    "4h":  ("۴ ساعته",  7,  4),
    "1d":  ("روزانه",   90, 1),
}


# ==========================================================
# ۲. دریافت داده
# ==========================================================
def fetch_market(days: int):
    """دریافت قیمت و حجم از CoinGecko."""
    try:
        r = requests.get(
            CG_MARKET,
            params={"vs_currency": "usd", "days": days},
            timeout=15,
        )
        r.raise_for_status()
        d = r.json()
        prices = [p[1] for p in d["prices"]]
        volumes = [v[1] for v in d["total_volumes"]]
        return prices, volumes
    except Exception as e:
        print(f"❌ CoinGecko: {e}")
        return None, None


def get_netflow():
    """جریان خالص صرافی از Kotecharts (فقط روزانه)."""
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
# ۳. موتور تحلیل
# ==========================================================
def aggregate(seq, factor, mode="mean"):
    """تجمیع داده برای ساخت کندل‌های بزرگ‌تر."""
    if factor <= 1 or not seq:
        return seq
    n = len(seq) // factor * factor
    t = seq[:n]
    fn = np.mean if mode == "mean" else np.sum
    return [float(fn(t[i:i + factor])) for i in range(0, n, factor)]


def compute_rsi(closes, period=14):
    """محاسبه RSI."""
    if len(closes) < period + 1:
        return 50.0
    arr = np.array(closes, dtype=float)
    d = np.diff(arr)
    g = np.where(d > 0, d, 0)
    l = np.where(d < 0, -d, 0)
    ag, al = g[-period:].mean(), l[-period:].mean()
    if al == 0:
        return 100.0
    rs = ag / al
    return 100 - 100 / (1 + rs)


def analyze(prices, volumes):
    """تحلیل کامل و صدور حکم."""
    if not prices or len(prices) < 15:
        return None

    closes = prices
    rsi = compute_rsi(closes)
    half = len(closes) // 2
    recent_change = (closes[-1] - closes[half]) / closes[half] * 100
    period_change = (closes[-1] - closes[0]) / closes[0] * 100

    avg_v = float(np.mean(volumes)) if volumes else 1.0
    spikes = sum(1 for v in volumes[-10:] if v > 2.5 * avg_v)
    recent_v = float(np.mean(volumes[-10:])) if len(volumes) >= 10 else avg_v
    prev_v = float(np.mean(volumes[-20:-10])) if len(volumes) >= 20 else recent_v
    vol_trend = (
        "up" if recent_v > prev_v * 1.3
        else ("down" if recent_v < prev_v * 0.7 else "flat")
    )

    bull, bear = 0, 0
    signals = []

    # ---- سیگنال ۱: RSI ----
    if rsi < 30:
        bull += 2
        signals.append(f"🟢 RSI={rsi:.1f} اشباع فروش")
    elif rsi < 40:
        bull += 1
        signals.append(f"🟢 RSI={rsi:.1f} نزدیک اشباع فروش")
    elif rsi > 70:
        bear += 2
        signals.append(f"🔴 RSI={rsi:.1f} اشباع خرید")
    elif rsi > 60:
        bear += 1
        signals.append(f"🔴 RSI={rsi:.1f} نزدیک اشباع خرید")

    # ---- سیگنال ۲: کندل‌های پرحجم ----
    if spikes >= 2 and recent_change < -0.5:
        bull += 2
        signals.append("🟢 حجم بالا + افت قیمت → احتمال جذب نهنگ")
    elif spikes >= 2 and recent_change > 0.5:
        bear += 2
        signals.append("🔴 حجم بالا + رشد قیمت → احتمال توزیع")
    elif spikes >= 1:
        if recent_change < 0:
            bull += 1
            signals.append("🟢 کندل با حجم بالا در افت (خرید پنهان)")
        else:
            bear += 1
            signals.append("🔴 کندل با حجم بالا در رشد (فروش پنهان)")

    # ---- سیگنال ۳: روند حجم ----
    if vol_trend == "up" and recent_change < 0:
        bull += 1
        signals.append("🟢 افزایش حجم همزمان با افت")
    elif vol_trend == "up" and recent_change > 0:
        bear += 1
        signals.append("🔴 افزایش حجم همزمان با رشد")

    # ---- صدور حکم ----
    diff = bull - bear
    if diff >= 3:
        verdict = "🟢🟢 انباشت قوی"
    elif diff >= 1:
        verdict = "🟢 انباشت ملایم"
    elif diff == 0:
        verdict = "⚪ خنثی"
    elif diff >= -2:
        verdict = "🔴 توزیع ملایم"
    else:
        verdict = "🔴🔴 توزیع قوی"

    return {
        "price": closes[-1],
        "change": period_change,
        "recent_change": recent_change,
        "rsi": rsi,
        "spikes": spikes,
        "vol_trend": vol_trend,
        "verdict": verdict,
        "signals": signals,
        "bull": bull,
        "bear": bear,
    }


# ==========================================================
# ۴. گزارش‌ها
# ==========================================================
def report_one(label, a, netflow=None):
    """گزارش یک تایم‌فریم."""
    L = [
        f"🐋 <b>تحلیل {label}</b>",
        f"⏰ {datetime.now().strftime('%H:%M:%S')}",
        "─" * 28,
        f"💰 قیمت: <b>${a['price']:,.0f}</b>",
        f"📊 تغییر دوره: {a['change']:+.2f}%",
        f"📉 RSI: <b>{a['rsi']:.1f}</b>",
        f"🐋 کندل‌های پرحجم اخیر: <b>{a['spikes']}</b>",
    ]
    if netflow is not None:
        e = "🟢" if netflow < 0 else ("🔴" if netflow > 0 else "⚪")
        L.append(f"📥 Netflow روزانه: <b>{netflow:,.0f} BTC</b> {e}")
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
    """گزارش همه تایم‌فریم‌ها."""
    L = [
        "🐋 <b>تحلیل همه تایم‌فریم‌ها</b>",
        f"⏰ {datetime.now().strftime('%H:%M:%S')}",
        "─" * 28,
    ]
    if netflow is not None:
        e = "🟢" if netflow < 0 else ("🔴" if netflow > 0 else "⚪")
        L += [
            f"📥 Netflow روزانه: <b>{netflow:,.0f} BTC</b> {e}",
            "─" * 28,
        ]

    for k, (label, _, _) in TIMEFRAMES.items():
        if k in results:
            r = results[k]
            L.append(
                f"<b>{label}:</b> {r['verdict']} | "
                f"RSI={r['rsi']:.0f} | {r['change']:+.1f}%"
            )

    if not results:
        L.append("❌ داده‌ای دریافت نشد")
        return "\n".join(L)

    tb = sum(r["bull"] for r in results.values())
    te = sum(r["bear"] for r in results.values())
    d = tb - te
    if d >= 5:
        overall = "🟢🟢 انباشت قوی در اکثر تایم‌فریم‌ها"
    elif d >= 2:
        overall = "🟢 انباشت ملایم"
    elif d >= -1:
        overall = "⚪ خنثی"
    elif d >= -4:
        overall = "🔴 توزیع ملایم"
    else:
        overall = "🔴🔴 توزیع قوی در اکثر تایم‌فریم‌ها"

    L += [
        "─" * 28,
        f"<b>حکم کلی: {overall}</b>",
        f"<i>مجموع آرا: 🟢 {tb} | 🔴 {te}</i>",
    ]
    if errors:
        L.append(f"\n⚠️ <i>دریافت داده ناموفق: {', '.join(errors)}</i>")
    return "\n".join(L)


# ==========================================================
# ۵. کیبوردها
# ==========================================================
def main_kb():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("۵ دقیقه", callback_data="tf_5m"),
         InlineKeyboardButton("۱۵ دقیقه", callback_data="tf_15m")],
        [InlineKeyboardButton("۳۰ دقیقه", callback_data="tf_30m"),
         InlineKeyboardButton("۱ ساعته", callback_data="tf_1h")],
        [InlineKeyboardButton("۴ ساعته", callback_data="tf_4h"),
         InlineKeyboardButton("روزانه", callback_data="tf_1d")],
        [InlineKeyboardButton("📊 همه تایم‌فریم‌ها", callback_data="tf_all")],
    ])


def back_kb(interval=None):
    if interval:
        return InlineKeyboardMarkup([[
            InlineKeyboardButton("🔄 بروزرسانی", callback_data=f"tf_{interval}"),
            InlineKeyboardButton("🔙 منوی اصلی", callback_data="menu"),
        ]])
    return InlineKeyboardMarkup([[
        InlineKeyboardButton("🔙 منوی اصلی", callback_data="menu"),
    ]])


# ==========================================================
# ۶. هندلرهای تلگرام
# ==========================================================
async def cmd_start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "🐋 <b>ربات تحلیل نهنگ‌های بیت‌کوین</b>\n\nیک تایم‌فریم انتخاب کن:",
        reply_markup=main_kb(),
        parse_mode="HTML",
    )


async def cmd_help(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "ℹ️ <b>راهنما</b>\n\n"
        "/start — منو\n"
        "/help — راهنما\n\n"
        "<b>حکم‌ها:</b>\n"
        "🟢 انباشت = بزرگان در حال خرید\n"
        "🔴 توزیع = بزرگان در حال فروش\n"
        "⚪ خنثی = بدون جهت واضح\n\n"
        "<b>منابع داده:</b>\n"
        "• CoinGecko (قیمت و حجم)\n"
        "• Kotecharts (Netflow صرافی)\n\n"
        "<b>سیگنال‌ها:</b>\n"
        "• RSI (اشباع خرید/فروش)\n"
        "• کندل‌های پرحجم\n"
        "• روند حجم\n"
        "• Netflow روزانه (در تایم‌فریم روزانه)",
        parse_mode="HTML",
    )


async def on_button(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    data = q.data

    # ---- منوی اصلی ----
    if data == "menu":
        await q.edit_message_text(
            "🐋 <b>ربات تحلیل نهنگ‌های بیت‌کوین</b>\n\nیک تایم‌فریم انتخاب کن:",
            reply_markup=main_kb(),
            parse_mode="HTML",
        )
        return

    # ---- همه تایم‌فریم‌ها ----
    if data == "tf_all":
        await q.edit_message_text("⏳ در حال تحلیل همه تایم‌فریم‌ها (حدود ۱۵ ثانیه)...")
        results = {}
        errors = []
        for k, (label, days, agg) in TIMEFRAMES.items():
            p, v = fetch_market(days)
            if not p or len(p) < 15:
                errors.append(label)
                time.sleep(2)
                continue
            pc = aggregate(p, agg, "mean")
            vc = aggregate(v, agg, "sum")
            a = analyze(pc, vc)
            if a:
                results[k] = a
            else:
                errors.append(label)
            time.sleep(2)

        report = report_all(results, get_netflow(), errors)
        await q.edit_message_text(
            report,
            reply_markup=back_kb(),
            parse_mode="HTML",
        )
        return

    # ---- یک تایم‌فریم مشخص ----
    if data.startswith("tf_"):
        key = data[3:]
        if key not in TIMEFRAMES:
            return
        label, days, agg = TIMEFRAMES[key]
        await q.edit_message_text(f"⏳ در حال تحلیل {label}...")

        p, v = fetch_market(days)
        if not p:
            await q.edit_message_text(
                "❌ خطا در دریافت داده از CoinGecko",
                reply_markup=back_kb(key),
            )
            return

        pc = aggregate(p, agg, "mean")
        vc = aggregate(v, agg, "sum")
        a = analyze(pc, vc)
        if not a:
            await q.edit_message_text(
                f"❌ داده کافی برای {label} نیست",
                reply_markup=back_kb(key),
            )
            return

        nf = get_netflow() if key == "1d" else None
        await q.edit_message_text(
            report_one(label, a, nf),
            reply_markup=back_kb(key),
            parse_mode="HTML",
        )


# ==========================================================
# ۷. اجرا
# ==========================================================
def main():
    if not BOT_TOKEN:
        print("❌ TELEGRAM_BOT_TOKEN تنظیم نشده است.")
        return
    app = Application.builder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("help", cmd_help))
    app.add_handler(CallbackQueryHandler(on_button))
    print("🚀 ربات روشن است — Ctrl+C برای توقف")
    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
