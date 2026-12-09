"""
🐋 Bitcoin Whale Analyzer Bot (v4)
==================================
- Netflow روی همه تایم‌فریم‌ها اثر می‌گذارد
- Retry برای CoinGecko
- نمایش شفاف تغییر اخیر + تغییر دوره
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

TIMEFRAMES = {
    "5m":  ("۵ دقیقه",  1,  1),
    "15m": ("۱۵ دقیقه", 1,  3),
    "30m": ("۳۰ دقیقه", 1,  6),
    "1h":  ("۱ ساعته",  2,  1),
    "4h":  ("۴ ساعته",  7,  4),
    "1d":  ("روزانه",   90, 1),
}

# وزن Netflow برای هر تایم‌فریم (روزانه تأثیر بیشتری دارد)
NETFLOW_WEIGHT = {
    "5m": 0, "15m": 0, "30m": 0,
    "1h": 1, "4h": 2, "1d": 3,
}


# ==========================================================
# ۲. دریافت داده با retry
# ==========================================================
def fetch_market(days: int, retries: int = 3):
    """دریافت داده از CoinGecko با تلاش مجدد در صورت خطا."""
    for attempt in range(retries):
        try:
            r = requests.get(
                CG_MARKET,
                params={"vs_currency": "usd", "days": days},
                timeout=20,
            )
            if r.status_code == 429:  # rate limit
                time.sleep(5 * (attempt + 1))
                continue
            r.raise_for_status()
            d = r.json()
            prices = [p[1] for p in d["prices"]]
            volumes = [v[1] for v in d["total_volumes"]]
            if prices:
                return prices, volumes
        except Exception as e:
            print(f"❌ CoinGecko (attempt {attempt+1}): {e}")
            time.sleep(3)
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
# ۳. موتور تحلیل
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
    """تحلیل کامل با در نظر گرفتن Netflow."""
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

    # ---- Netflow (وزن‌دار بر اساس تایم‌فریم) ----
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
        "price": closes[-1],
        "change": period_change,
        "recent_change": recent_change,
        "rsi": rsi,
        "spikes": spikes,
        "verdict": verdict,
        "signals": signals,
        "bull": bull,
        "bear": bear,
    }


# ==========================================================
# ۴. گزارش‌ها
# ==========================================================
def fmt_netflow(nf):
    if nf is None:
        return ""
    e = "🟢" if nf < 0 else ("🔴" if nf > 0 else "⚪")
    return f"\n📥 Netflow روزانه: <b>{nf:,.0f} BTC</b> {e}"


def report_one(label, a, netflow=None):
    L = [
        f"🐋 <b>تحلیل {label}</b>",
        f"⏰ {datetime.now().strftime('%H:%M:%S')}",
        "─" * 28,
        f"💰 قیمت: <b>${a['price']:,.0f}</b>",
        f"📊 تغییر اخیر (نیمه دوره): {a['recent_change']:+.2f}%",
        f"📊 تغییر از ابتدای دوره: {a['change']:+.2f}%",
        f"📉 RSI: <b>{a['rsi']:.1f}</b>",
        f"🐋 کندل‌های پرحجم اخیر: <b>{a['spikes']}</b>",
    ]
    nf_line = fmt_netflow(netflow)
    if nf_line:
        L.append(nf_line.strip())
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
    nf_line = fmt_netflow(netflow)
    if nf_line:
        L += [nf_line.strip(), "─" * 28]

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
    if d >= 5:    overall = "🟢🟢 انباشت قوی در اکثر تایم‌فریم‌ها"
    elif d >= 2:  overall = "🟢 انباشت ملایم"
    elif d >= -1: overall = "⚪ خنثی"
    elif d >= -4: overall = "🔴 توزیع ملایم"
    else:         overall = "🔴🔴 توزیع قوی در اکثر تایم‌فریم‌ها"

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
# ۶. هندلرها
# ==========================================================
async def cmd_start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "🐋 <b>ربات تحلیل نهنگ‌های بیت‌کوین</b>\n\nیک تایم‌فریم انتخاب کن:",
        reply_markup=main_kb(), parse_mode="HTML",
    )


async def cmd_help(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "ℹ️ <b>راهنما</b>\n\n/start — منو\n/help — راهنما\n\n"
        "<b>حکم‌ها:</b>\n🟢 انباشت = بزرگان در حال خرید\n"
        "🔴 توزیع = بزرگان در حال فروش\n⚪ خنثی = بدون جهت واضح\n\n"
        "<b>سیگنال‌ها:</b>\n• RSI\n• کندل‌های پرحجم\n"
        "• Netflow (با وزن بیشتر در ۴ ساعته و روزانه)",
        parse_mode="HTML",
    )


async def on_button(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    data = q.data

    if data == "menu":
        await q.edit_message_text(
            "🐋 <b>ربات تحلیل نهنگ‌های بیت‌کوین</b>\n\nیک تایم‌فریم انتخاب کن:",
            reply_markup=main_kb(), parse_mode="HTML",
        )
        return

    # ---- همه تایم‌فریم‌ها ----
    if data == "tf_all":
        await q.edit_message_text("⏳ در حال تحلیل همه تایم‌فریم‌ها (حدود ۲۰ ثانیه)...")
        netflow = get_netflow()
        results = {}
        errors = []
        for k, (label, days, agg) in TIMEFRAMES.items():
            p, v = fetch_market(days)
            if not p or len(p) < 15:
                errors.append(label)
                time.sleep(1)
                continue
            pc = aggregate(p, agg, "mean")
            vc = aggregate(v, agg, "sum")
            a = analyze(pc, vc, netflow=netflow, tf_key=k)
            if a:
                results[k] = a
            else:
                errors.append(label)
            time.sleep(1)

        report = report_all(results, netflow, errors)
        await q.edit_message_text(report, reply_markup=back_kb(), parse_mode="HTML")
        return

    # ---- یک تایم‌فریم ----
    if data.startswith("tf_"):
        key = data[3:]
        if key not in TIMEFRAMES:
            return
        label, days, agg = TIMEFRAMES[key]
        await q.edit_message_text(f"⏳ در حال تحلیل {label}...")

        p, v = fetch_market(days)
        if not p:
            await q.edit_message_text(
                f"❌ خطا در دریافت داده از CoinGecko برای {label}",
                reply_markup=back_kb(key),
            )
            return

        pc = aggregate(p, agg, "mean")
        vc = aggregate(v, agg, "sum")
        netflow = get_netflow()
        a = analyze(pc, vc, netflow=netflow, tf_key=key)

        if not a:
            await q.edit_message_text(
                f"❌ داده کافی نیست ({len(p)} کندل)",
                reply_markup=back_kb(key),
            )
            return

        await q.edit_message_text(
            report_one(label, a, netflow),
            reply_markup=back_kb(key), parse_mode="HTML",
        )


# ==========================================================
# ۷. اجرا
# ==========================================================
def main():
    if not BOT_TOKEN:
        print("❌ TELEGRAM_BOT_TOKEN تنظیم نشده.")
        return
    app = Application.builder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("help", cmd_help))
    app.add_handler(CallbackQueryHandler(on_button))
    print("🚀 ربات روشن است")
    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
