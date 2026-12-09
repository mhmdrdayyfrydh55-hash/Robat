"""
🐋 Bitcoin Whale Analyzer Bot
==============================
ربات تلگرام تحلیل رفتار نهنگ‌های بازار بیت‌کوین

قابلیت‌ها:
    - کیبورد اینلاین با ۶ تایم‌فریم + دکمه «همه تایم‌فریم‌ها»
    - تحلیل CVD، RSI، کندل‌های بزرگ، واگرایی
    - متن و حکم فارسی
    - برای تایم‌فریم روزانه و «همه»، از داده آن‌چین هم استفاده می‌شود

نصب:
    pip install -r requirements.txt

اجرا (لوکال یا VPS):
    python bot.py
"""

import os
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

BINANCE_KLINES = "https://api.binance.com/api/v3/klines"

TIMEFRAMES = {
    "5m":  "۵ دقیقه",
    "15m": "۱۵ دقیقه",
    "30m": "۳۰ دقیقه",
    "1h":  "۱ ساعته",
    "4h":  "۴ ساعته",
    "1d":  "روزانه",
}


# ==========================================================
# ۲. دریافت داده
# ==========================================================
def fetch_klines(interval: str, limit: int = 100):
    """دریافت کندل‌ها از Binance (رایگان)."""
    try:
        r = requests.get(
            BINANCE_KLINES,
            params={"symbol": "BTCUSDT", "interval": interval, "limit": limit},
            timeout=10,
        )
        r.raise_for_status()
        return r.json()
    except Exception as e:
        print(f"❌ klines {interval}: {e}")
        return None


def get_netflow():
    """جریان خالص صرافی از Kotecharts (فقط داده روزانه)."""
    if not KOTE_API_KEY:
        return None
    try:
        from kotecharts import KoteCharts
        kc = KoteCharts(api_key=KOTE_API_KEY)
        raw = kc.latest("exchange-netflow")
        if isinstance(raw, dict):
            for key in ("exNetBtc", "netflow", "value"):
                if key in raw and isinstance(raw[key], (int, float)):
                    return raw[key]
        if isinstance(raw, (int, float)):
            return raw
    except Exception as e:
        print(f"❌ netflow: {e}")
    return None


# ==========================================================
# ۳. موتور تحلیل
# ==========================================================
def compute_rsi(closes, period: int = 14):
    """محاسبه RSI از لیست قیمت‌های بسته شدن."""
    if len(closes) < period + 1:
        return 50.0
    arr = np.array(closes, dtype=float)
    deltas = np.diff(arr)
    gains = np.where(deltas > 0, deltas, 0)
    losses = np.where(deltas < 0, -deltas, 0)
    avg_gain = gains[-period:].mean()
    avg_loss = losses[-period:].mean()
    if avg_loss == 0:
        return 100.0
    rs = avg_gain / avg_loss
    return 100 - 100 / (1 + rs)


def analyze_klines(klines):
    """
    تحلیل کامل:
    - CVD (Cumulative Volume Delta) از taker_buy_base
    - RSI
    - کندل‌های بزرگ (ناهنجاری حجم)
    - واگرایی قیمت و CVD
    """
    closes = [float(k[4]) for k in klines]
    volumes = [float(k[5]) for k in klines]
    taker_buys = [float(k[9]) for k in klines]

    # Delta هر کندل = 2*taker_buy - total (تقریب فشار خرید خالص)
    deltas = [2 * tb - v for tb, v in zip(taker_buys, volumes)]
    cvd_total = sum(deltas)
    half = len(deltas) // 2
    cvd_recent = sum(deltas[half:])     # نیمه دوم = رفتار اخیر

    price_change = (closes[-1] - closes[0]) / closes[0] * 100
    recent_change = (closes[-1] - closes[half]) / closes[half] * 100
    rsi = compute_rsi(closes)

    avg_vol = sum(volumes) / len(volumes)
    large_idx = [i for i, v in enumerate(volumes) if v > 2.5 * avg_vol]
    recent_large = [i for i in large_idx if i >= len(volumes) - 10]

    votes_bull, votes_bear = 0, 0
    signals = []

    # ---- سیگنال ۱: واگرایی CVD ----
    if cvd_recent > 0 and recent_change < -0.5:
        votes_bull += 2
        signals.append("🟢 واگرایی مثبت CVD: فشار خرید پنهان هنگام افت قیمت")
    elif cvd_recent < 0 and recent_change > 0.5:
        votes_bear += 2
        signals.append("🔴 واگرایی منفی CVD: فشار فروش پنهان هنگام رشد قیمت")
    elif cvd_recent > 0:
        votes_bull += 1
        signals.append("🟢 CVD نیمه دوم مثبت (خریداران غالب)")
    elif cvd_recent < 0:
        votes_bear += 1
        signals.append("🔴 CVD نیمه دوم منفی (فروشندگان غالب)")

    # ---- سیگنال ۲: RSI ----
    if rsi < 30:
        votes_bull += 2
        signals.append(f"🟢 RSI={rsi:.1f} اشباع فروش")
    elif rsi < 40:
        votes_bull += 1
        signals.append(f"🟢 RSI={rsi:.1f} نزدیک اشباع فروش")
    elif rsi > 70:
        votes_bear += 2
        signals.append(f"🔴 RSI={rsi:.1f} اشباع خرید")
    elif rsi > 60:
        votes_bear += 1
        signals.append(f"🔴 RSI={rsi:.1f} نزدیک اشباع خرید")

    # ---- سیگنال ۳: کندل‌های بزرگ اخیر ----
    if len(recent_large) >= 2:
        if recent_change < 0:
            votes_bull += 1
            signals.append("🟢 حجم بالا همراه با افت قیمت → احتمال جذب توسط نهنگ")
        else:
            votes_bear += 1
            signals.append("🔴 حجم بالا همراه با رشد قیمت → احتمال توزیع")

    # ---- صدور حکم ----
    diff = votes_bull - votes_bear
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
        "change": price_change,
        "rsi": rsi,
        "cvd": cvd_total,
        "cvd_recent": cvd_recent,
        "large_candles": len(recent_large),
        "verdict": verdict,
        "signals": signals,
        "votes_bull": votes_bull,
        "votes_bear": votes_bear,
    }


# ==========================================================
# ۴. ساخت گزارش فارسی
# ==========================================================
def format_tf_report(label: str, a: dict, netflow=None) -> str:
    lines = [f"🐋 <b>تحلیل تایم‌فریم {label}</b>",
             f"⏰ {datetime.now().strftime('%H:%M:%S')}",
             "─" * 28,
             f"💰 قیمت: <b>${a['price']:,.0f}</b>",
             f"📊 تغییر دوره: {a['change']:+.2f}%",
             f"📉 RSI: <b>{a['rsi']:.1f}</b>",
             f"⚡️ CVD دوره: <b>{a['cvd']:+,.1f}</b>",
             f"🐋 کندل‌های بزرگ اخیر: <b>{a['large_candles']}</b>"]

    if netflow is not None:
        emoji = "🟢" if netflow < 0 else ("🔴" if netflow > 0 else "⚪")
        lines.append(f"📥 Netflow روزانه: <b>{netflow:,.0f} BTC</b> {emoji}")

    lines.append("─" * 28)
    lines.append(f"<b>حکم: {a['verdict']}</b>")
    lines.append(f"<i>آرا: 🟢 {a['votes_bull']} | 🔴 {a['votes_bear']}</i>")

    if a["signals"]:
        lines.append("\n<b>سیگنال‌ها:</b>")
        for s in a["signals"]:
            lines.append(f"  • {s}")

    return "\n".join(lines)


def format_all_report(results: dict, netflow=None) -> str:
    lines = ["🐋 <b>تحلیل همه تایم‌فریم‌ها</b>",
             f"⏰ {datetime.now().strftime('%H:%M:%S')}",
             "─" * 28]

    if netflow is not None:
        emoji = "🟢" if netflow < 0 else ("🔴" if netflow > 0 else "⚪")
        lines.append(f"📥 Netflow روزانه: <b>{netflow:,.0f} BTC</b> {emoji}")
        lines.append("─" * 28)

    for interval, label in TIMEFRAMES.items():
        if interval in results:
            r = results[interval]
            lines.append(
                f"<b>{label}:</b> {r['verdict']} | "
                f"RSI={r['rsi']:.0f} | {r['change']:+.1f}%"
            )

    total_bull = sum(r["votes_bull"] for r in results.values())
    total_bear = sum(r["votes_bear"] for r in results.values())
    diff = total_bull - total_bear

    if diff >= 5:
        overall = "🟢🟢 انباشت قوی در اکثر تایم‌فریم‌ها"
    elif diff >= 2:
        overall = "🟢 انباشت ملایم"
    elif diff >= -1:
        overall = "⚪ خنثی"
    elif diff >= -4:
        overall = "🔴 توزیع ملایم"
    else:
        overall = "🔴🔴 توزیع قوی در اکثر تایم‌فریم‌ها"

    lines.append("─" * 28)
    lines.append(f"<b>حکم کلی: {overall}</b>")
    lines.append(f"<i>مجموع آرا: 🟢 {total_bull} | 🔴 {total_bear}</i>")
    return "\n".join(lines)


# ==========================================================
# ۵. کیبوردها
# ==========================================================
def build_main_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("۵ دقیقه", callback_data="tf_5m"),
         InlineKeyboardButton("۱۵ دقیقه", callback_data="tf_15m")],
        [InlineKeyboardButton("۳۰ دقیقه", callback_data="tf_30m"),
         InlineKeyboardButton("۱ ساعته", callback_data="tf_1h")],
        [InlineKeyboardButton("۴ ساعته", callback_data="tf_4h"),
         InlineKeyboardButton("روزانه", callback_data="tf_1d")],
        [InlineKeyboardButton("📊 همه تایم‌فریم‌ها", callback_data="tf_all")],
    ])


def build_back_keyboard(interval: str = None) -> InlineKeyboardMarkup:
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
async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "🐋 <b>ربات تحلیل نهنگ‌های بیت‌کوین</b>\n\n"
        "یک تایم‌فریم انتخاب کن تا تحلیل رفتار بزرگان بازار رو ببینی:",
        reply_markup=build_main_keyboard(),
        parse_mode="HTML",
    )


async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "ℹ️ <b>راهنما</b>\n\n"
        "/start — نمایش منو\n"
        "/help  — همین پیام\n\n"
        "<b>راهنمای حکم‌ها:</b>\n"
        "🟢 انباشت = بزرگان در حال خرید\n"
        "🔴 توزیع = بزرگان در حال فروش\n"
        "⚪ خنثی = بازار بدون جهت واضح\n\n"
        "<b>سیگنال‌های تحلیل‌شده:</b>\n"
        "• واگرایی CVD (فشار خرید/فروش پنهان)\n"
        "• RSI (اشباع خرید/فروش)\n"
        "• کندل‌های بزرگ (فعالیت نهنگ)\n"
        "• Netflow صرافی (روزانه)",
        parse_mode="HTML",
    )


async def handle_button(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    data = query.data

    # ---- بازگشت به منو ----
    if data == "menu":
        await query.edit_message_text(
            "🐋 <b>ربات تحلیل نهنگ‌های بیت‌کوین</b>\n\nیک تایم‌فریم انتخاب کن:",
            reply_markup=build_main_keyboard(),
            parse_mode="HTML",
        )
        return

    # ---- همه تایم‌فریم‌ها ----
    if data == "tf_all":
        await query.edit_message_text("⏳ در حال تحلیل همه تایم‌فریم‌ها...")
        results = {}
        for interval in TIMEFRAMES:
            klines = fetch_klines(interval)
            if klines:
                results[interval] = analyze_klines(klines)

        if not results:
            await query.edit_message_text(
                "❌ خطا در دریافت داده از Binance",
                reply_markup=build_back_keyboard(),
            )
            return

        netflow = get_netflow()
        await query.edit_message_text(
            format_all_report(results, netflow),
            reply_markup=build_back_keyboard(),
            parse_mode="HTML",
        )
        return

    # ---- یک تایم‌فریم مشخص ----
    if data.startswith("tf_"):
        interval = data[3:]
        if interval not in TIMEFRAMES:
            return

        await query.edit_message_text(f"⏳ در حال تحلیل {TIMEFRAMES[interval]}...")

        klines = fetch_klines(interval)
        if not klines:
            await query.edit_message_text(
                "❌ خطا در دریافت داده از Binance",
                reply_markup=build_back_keyboard(interval),
            )
            return

        analysis = analyze_klines(klines)
        netflow = get_netflow() if interval == "1d" else None
        text = format_tf_report(TIMEFRAMES[interval], analysis, netflow)

        await query.edit_message_text(
            text,
            reply_markup=build_back_keyboard(interval),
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
    app.add_handler(CallbackQueryHandler(handle_button))

    print("🚀 ربات در حال اجراست — Ctrl+C برای توقف")
    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
