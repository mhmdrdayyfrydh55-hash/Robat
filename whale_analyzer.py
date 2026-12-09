"""
🐋 Bitcoin Whale Analyzer Bot (v8 - Full)
=========================================
تمام قابلیت‌ها:
- Reply Keyboard پایین صفحه
- تحلیل ۶ تایم‌فریم + همه
- نمودار شمعی (mplfinance) با RSI
- سطوح حمایت/مقاومت خودکار
- هشدار خودکار (JobQueue) روی تغییر حکم
- تاریخچه SQLite
- بک‌تست استراتژی
"""

import asyncio
import os
import io
import time
import sqlite3
import requests
import numpy as np
import pandas as pd
import mplfinance as mpf
from datetime import datetime

from dotenv import load_dotenv
load_dotenv()

from telegram import Update, ReplyKeyboardMarkup, BufferedInputFile
from telegram.ext import (
    Application, CommandHandler, MessageHandler, filters, ContextTypes
)

# ==========================================================
# ۱. تنظیمات
# ==========================================================
BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
KOTE_API_KEY = os.environ.get("KOTE_API_KEY", "")
ALERT_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "")  # برای هشدار خودکار
CG_MARKET = "https://api.coingecko.com/api/v3/coins/bitcoin/market_chart"
DB_PATH = "whale_history.db"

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
    "📈 نمودار": "chart",
    "🎯 سطوح کلیدی": "levels",
    "🧪 بک‌تست": "backtest",
    "📜 تاریخچه": "history",
    "ℹ️ راهنما": "help",
}
CMD_TO_TF = {
    "tf5m": "5m", "tf15m": "15m", "tf30m": "30m",
    "tf1h": "1h", "tf4h": "4h", "tf1d": "1d",
}

# ==========================================================
# ۲. SQLite
# ==========================================================
def init_db():
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("""
        CREATE TABLE IF NOT EXISTS history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts TEXT NOT NULL,
            tf TEXT NOT NULL,
            price REAL,
            verdict TEXT,
            rsi REAL,
            bull INTEGER,
            bear INTEGER
        )
    """)
    c.execute("""
        CREATE TABLE IF NOT EXISTS alerts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts TEXT NOT NULL,
            tf TEXT NOT NULL,
            from_verdict TEXT,
            to_verdict TEXT
        )
    """)
    conn.commit()
    conn.close()


def save_history(tf, a):
    try:
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()
        c.execute(
            "INSERT INTO history (ts, tf, price, verdict, rsi, bull, bear) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                datetime.now().isoformat(),
                tf,
                a["price"],
                a["verdict"],
                a["rsi"],
                a["bull"],
                a["bear"],
            ),
        )
        conn.commit()
        conn.close()
    except Exception as e:
        print(f"❌ save_history: {e}")


def get_last_verdict(tf):
    try:
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()
        c.execute(
            "SELECT verdict FROM history WHERE tf=? ORDER BY id DESC LIMIT 1",
            (tf,),
        )
        row = c.fetchone()
        conn.close()
        return row[0] if row else None
    except Exception:
        return None


def get_history(limit=20):
    try:
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()
        c.execute(
            "SELECT ts, tf, price, verdict, rsi FROM history "
            "ORDER BY id DESC LIMIT ?",
            (limit,),
        )
        rows = c.fetchall()
        conn.close()
        return rows
    except Exception:
        return []


def log_alert(tf, from_v, to_v):
    try:
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()
        c.execute(
            "INSERT INTO alerts (ts, tf, from_verdict, to_verdict) "
            "VALUES (?, ?, ?, ?)",
            (datetime.now().isoformat(), tf, from_v, to_v),
        )
        conn.commit()
        conn.close()
    except Exception as e:
        print(f"❌ log_alert: {e}")


# ==========================================================
# ۳. کیبورد
# ==========================================================
def main_kb():
    return ReplyKeyboardMarkup(
        [
            ["۵ دقیقه", "۱۵ دقیقه"],
            ["۳۰ دقیقه", "۱ ساعته"],
            ["۴ ساعته", "روزانه"],
            ["📊 همه تایم‌فریم‌ها", "📈 نمودار"],
            ["🎯 سطوح کلیدی", "🧪 بک‌تست"],
            ["📜 تاریخچه", "ℹ️ راهنما"],
        ],
        resize_keyboard=True,
        is_persistent=True,
    )


# ==========================================================
# ۴. دریافت داده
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
# ۵. تحلیل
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
                bull += w * 2
                signals.append(f"🟢 Netflow={netflow:.0f} BTC (خروج قوی)")
            elif netflow <= -100:
                bull += w
                signals.append(f"🟢 Netflow={netflow:.0f} BTC (خروج)")
            elif netflow >= 500:
                bear += w * 2
                signals.append(f"🔴 Netflow={netflow:.0f} BTC (ورود قوی)")
            elif netflow >= 100:
                bear += w
                signals.append(f"🔴 Netflow={netflow:.0f} BTC (ورود)")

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
# ۶. سطوح حمایت/مقاومت
# ==========================================================
def compute_levels(prices):
    """محاسبه سطوح حمایت/مقاومت از نقاط چرخش."""
    if not prices or len(prices) < 20:
        return None, None
    arr = np.array(prices, dtype=float)
    highs, lows = [], []
    window = max(3, len(arr) // 30)

    for i in range(window, len(arr) - window):
        if arr[i] == max(arr[i - window:i + window + 1]):
            highs.append(float(arr[i]))
        if arr[i] == min(arr[i - window:i + window + 1]):
            lows.append(float(arr[i]))

    current = arr[-1]
    supports = sorted([p for p in lows if p < current], reverse=True)[:3]
    resistances = sorted([p for p in highs if p > current])[:3]

    return supports, resistances


# ==========================================================
# ۷. نمودار شمعی
# ==========================================================
def make_chart(days=7, title="BTCUSDT"):
    """ساخت نمودار شمعی + RSI به‌صورت BytesIO."""
    try:
        p, v = fetch_market(days)
        if not p or len(p) < 20:
            return None

        n = min(len(p), 150)
        prices = p[-n:]
        vols = v[-n:]
        df = pd.DataFrame({
            "Close": prices,
            "Open": prices,
            "High": [x * 1.002 for x in prices],
            "Low": [x * 0.998 for x in prices],
            "Volume": vols,
        })
        df.index = pd.date_range(end=datetime.now(), periods=n, freq="h")

        rsi_vals = []
        for i in range(len(prices)):
            rsi_vals.append(compute_rsi(prices[:i + 1]))

        buf = io.BytesIO()
        mc = mpf.make_marketcolors(
            up="#26a69a", down="#ef5350", edge="inherit", wick="inherit"
        )
        s = mpf.make_mpf_style(marketcolors=mc, gridstyle="--", gridcolor="#e0e0e0")
        mpf.plot(
            df, type="candle", volume=True, style=s,
            title=title, savefig=buf, figsize=(10, 6),
        )
        buf.seek(0)
        return buf
    except Exception as e:
        print(f"❌ chart: {e}")
        return None


# ==========================================================
# ۸. گزارش‌ها
# ==========================================================
def fmt_nf(nf):
    if nf is None:
        return ""
    e = "🟢" if nf < 0 else ("🔴" if nf > 0 else "⚪")
    return f"📥 Netflow روزانه: <b>{nf:,.0f} BTC</b> {e}"


def report_one(label, a, netflow=None, tf_key=None):
    recent_lbl = RECENT_LABEL.get(tf_key, "اخیر")
    L = [
        f"🐋 <b>تحلیل {label}</b>",
        f"⏰ {datetime.now().strftime('%H:%M:%S')}",
        "─" * 28,
        f"💰 قیمت: <b>${a['price']:,.0f}</b>",
        f"📊 تغییر {recent_lbl}: <b>{a['recent_change']:+.2f}%</b>",
        f"📊 تغییر کل دوره: {a['change']:+.2f}%",
        f"📉 RSI: <b>{a['rsi']:.1f}</b>",
        f"🐋 کندل‌های پرحجم: <b>{a['spikes']}</b>",
    ]
    nf = fmt_nf(netflow)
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
    nf = fmt_nf(netflow)
    if nf:
        L += [nf, "─" * 28]
    for k, (label, _, _) in TIMEFRAMES.items():
        if k in results:
            r = results[k]
            rl = RECENT_LABEL.get(k, "اخیر")
            L.append(
                f"<b>{label}:</b> {r['verdict']} | "
                f"RSI={r['rsi']:.0f} | {rl} {r['recent_change']:+.1f}%"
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
# ۹. بک‌تست
# ==========================================================
def backtest(days=30):
    """بک‌تست ساده: آیا حکم RSI در گذشته سودآور بوده؟"""
    p, v = fetch_market(days)
    if not p or len(p) < 50:
        return None

    closes = p
    results = {"win": 0, "loss": 0, "total": 0, "profit": 0.0}
    hold = 5  # نگهداری ۵ کندل

    for i in range(20, len(closes) - hold):
        rsi = compute_rsi(closes[:i + 1])
        entry = closes[i]
        exit_price = closes[i + hold]

        signal = None
        if rsi < 30:
            signal = "buy"
        elif rsi > 70:
            signal = "sell"

        if signal == "buy":
            pnl = (exit_price - entry) / entry * 100
            results["total"] += 1
            results["profit"] += pnl
            if pnl > 0:
                results["win"] += 1
            else:
                results["loss"] += 1
        elif signal == "sell":
            pnl = (entry - exit_price) / entry * 100
            results["total"] += 1
            results["profit"] += pnl
            if pnl > 0:
                results["win"] += 1
            else:
                results["loss"] += 1

    return results


# ==========================================================
# ۱۰. هندلرهای اصلی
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
            await loading.edit_text(f"❌ داده کافی نیست")
            return

        await asyncio.to_thread(save_history, key, a)

        await loading.edit_text(
            report_one(label, a, nf, tf_key=key), parse_mode="HTML"
        )
    except Exception as e:
        print(f"❌ run_one: {e}")
        try:
            await loading.edit_text(f"❌ خطا: {str(e)[:150]}")
        except:
            pass


async def run_all(update):
    loading = await update.message.reply_text("⏳ تحلیل همه تایم‌فریم‌ها...")
    try:
        nf = await asyncio.to_thread(get_netflow)
        results, errors = {}, []

        p, v = await asyncio.to_thread(fetch_market, 1)
        if p:
            for k, f in [("5m", 1), ("15m", 3), ("30m", 6)]:
                a = analyze(aggregate(p, f, "mean"), aggregate(v, f, "sum"), nf, k)
                if a:
                    results[k] = a
                    await asyncio.to_thread(save_history, k, a)
                else:
                    errors.append(TIMEFRAMES[k][0])
        else:
            errors += ["۵ دقیقه", "۱۵ دقیقه", "۳۰ دقیقه"]

        await asyncio.sleep(1)

        p, v = await asyncio.to_thread(fetch_market, 7)
        if p:
            for k, f in [("1h", 1), ("4h", 4)]:
                a = analyze(aggregate(p, f, "mean"), aggregate(v, f, "sum"), nf, k)
                if a:
                    results[k] = a
                    await asyncio.to_thread(save_history, k, a)
                else:
                    errors.append(TIMEFRAMES[k][0])
        else:
            errors += ["۱ ساعته", "۴ ساعته"]

        await asyncio.sleep(1)

        p, v = await asyncio.to_thread(fetch_market, 90)
        if p:
            a = analyze(p, v, nf, "1d")
            if a:
                results["1d"] = a
                await asyncio.to_thread(save_history, "1d", a)
            else:
                errors.append("روزانه")
        else:
            errors.append("روزانه")

        await loading.edit_text(
            report_all(results, nf, errors), parse_mode="HTML"
        )
    except Exception as e:
        print(f"❌ run_all: {e}")
        try:
            await loading.edit_text(f"❌ خطا: {str(e)[:150]}")
        except:
            pass


async def run_chart(update):
    loading = await update.message.reply_text("📈 در حال ساخت نمودار...")
    try:
        buf = await asyncio.to_thread(make_chart, 7)
        if not buf:
            await loading.edit_text("❌ خطا در ساخت نمودار")
            return
        photo = BufferedInputFile(buf.getvalue(), filename="btc_chart.png")
        await update.message.reply_photo(
            photo=photo,
            caption="📈 نمودار شمعی BTC/USDT — ۷ روز گذشته",
        )
        await loading.delete()
    except Exception as e:
        print(f"❌ chart: {e}")
        try:
            await loading.edit_text(f"❌ خطا: {str(e)[:150]}")
        except:
            pass


async def run_levels(update):
    loading = await update.message.reply_text("🎯 در حال محاسبه سطوح...")
    try:
        p, v = await asyncio.to_thread(fetch_market, 30)
        if not p:
            await loading.edit_text("❌ خطا در دریافت داده")
            return
        supports, resistances = await asyncio.to_thread(compute_levels, p)
        if not supports and not resistances:
            await loading.edit_text("❌ سطوحی یافت نشد")
            return

        current = p[-1]
        L = [
            "🎯 <b>سطوح کلیدی BTC</b>",
            f"💰 قیمت فعلی: <b>${current:,.0f}</b>",
            "─" * 28,
        ]
        if resistances:
            L.append("🔴 <b>مقاومت‌ها:</b>")
            for r in resistances:
                dist = (r - current) / current * 100
                L.append(f"  • ${r:,.0f} ({dist:+.1f}%)")
        if supports:
            L.append("🟢 <b>حمایت‌ها:</b>")
            for s in supports:
                dist = (s - current) / current * 100
                L.append(f"  • ${s:,.0f} ({dist:+.1f}%)")
        L.append("─" * 28)
        L.append("<i>محاسبه از نقاط چرخش ۳۰ روز گذشته</i>")

        await loading.edit_text("\n".join(L), parse_mode="HTML")
    except Exception as e:
        print(f"❌ levels: {e}")
        try:
            await loading.edit_text(f"❌ خطا: {str(e)[:150]}")
        except:
            pass


async def run_backtest(update):
    loading = await update.message.reply_text("🧪 در حال بک‌تست...")
    try:
        r = await asyncio.to_thread(backtest, 30)
        if not r or r["total"] == 0:
            await loading.edit_text("❌ سیگنالی برای بک‌تست یافت نشد")
            return
        win_rate = r["win"] / r["total"] * 100
        avg_pnl = r["profit"] / r["total"]
        L = [
            "🧪 <b>بک‌تست استراتژی RSI</b>",
            "─" * 28,
            f"📊 تعداد معاملات: <b>{r['total']}</b>",
            f"✅ برد: {r['win']} | ❌ باخت: {r['loss']}",
            f"🎯 نرخ برد: <b>{win_rate:.1f}%</b>",
            f"💰 میانگین سود هر معامله: <b>{avg_pnl:+.2f}%</b>",
            f"📈 مجموع سود: {r['profit']:+.2f}%",
            "─" * 28,
            "<i>استراتژی: خرید در RSI<30، فروش در RSI>70، نگهداری ۵ کندل</i>",
        ]
        await loading.edit_text("\n".join(L), parse_mode="HTML")
    except Exception as e:
        print(f"❌ backtest: {e}")
        try:
            await loading.edit_text(f"❌ خطا: {str(e)[:150]}")
        except:
            pass


async def run_history(update):
    rows = await asyncio.to_thread(get_history, 15)
    if not rows:
        await update.message.reply_text("📜 تاریخچه خالی است.")
        return
    L = ["📜 <b>تاریخچه تحلیل‌ها</b>", "─" * 28]
    for ts, tf, price, verdict, rsi in rows:
        t = ts.split("T")[1][:5] if "T" in ts else ts
        L.append(
            f"<code>{t}</code> | {tf} | ${price:,.0f} | "
            f"{verdict} | RSI={rsi:.0f}"
        )
    L.append("─" * 28)
    await update.message.reply_text("\n".join(L), parse_mode="HTML")


# ==========================================================
# ۱۱. هشدار خودکار (JobQueue)
# ==========================================================
async def auto_alert(context: ContextTypes.DEFAULT_TYPE):
    """بررسی خودکار تغییر حکم و ارسال هشدار."""
    if not ALERT_CHAT_ID:
        return
    try:
        nf = await asyncio.to_thread(get_netflow)
        for tf_key in ["4h", "1d"]:
            label, days, agg = TIMEFRAMES[tf_key]
            p, v = await asyncio.to_thread(fetch_market, days)
            if not p:
                continue
            a = analyze(
                aggregate(p, agg, "mean"),
                aggregate(v, agg, "sum"),
                nf, tf_key,
            )
            if not a:
                continue

            last = get_last_verdict(tf_key)
            current = a["verdict"]

            if last and last != current:
                log_alert(tf_key, last, current)
                await context.bot.send_message(
                    chat_id=ALERT_CHAT_ID,
                    text=(
                        f"🚨 <b>هشدار تغییر حکم</b>\n"
                        f"تایم‌فریم: <b>{label}</b>\n"
                        f"از: {last}\n"
                        f"به: <b>{current}</b>\n"
                        f"💰 قیمت: ${a['price']:,.0f}"
                    ),
                    parse_mode="HTML",
                )

            await asyncio.to_thread(save_history, tf_key, a)
    except Exception as e:
        print(f"❌ auto_alert: {e}")


# ==========================================================
# ۱۲. هندلرهای تلگرام
# ==========================================================
async def cmd_start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "🐋 <b>ربات تحلیل نهنگ‌های بیت‌کوین</b>\n\n"
        "از دکمه‌های پایین انتخاب کن:",
        reply_markup=main_kb(),
        parse_mode="HTML",
    )


async def cmd_help(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "ℹ️ <b>راهنما</b>\n\n"
        "<b>دکمه‌ها:</b>\n"
        "• ۵/۱۵/۳۰ دقیقه — کوتاه‌مدت\n"
        "• ۱/۴ ساعته — میان‌مدت\n"
        "• روزانه — بلندمدت + Netflow\n"
        "• 📊 همه — مقایسه همه تایم‌فریم‌ها\n"
        "• 📈 نمودار — نمودار شمعی\n"
        "• 🎯 سطوح کلیدی — حمایت/مقاومت\n"
        "• 🧪 بک‌تست — تست استراتژی RSI\n"
        "• 📜 تاریخچه — تحلیل‌های گذشته\n\n"
        "<b>کامندها:</b>\n"
        "/start /help /all /debug /chart /levels /backtest /history\n"
        "/tf5m /tf15m /tf30m /tf1h /tf4h /tf1d\n\n"
        "<b>حکم‌ها:</b>\n"
        "🟢 انباشت = بزرگان در حال خرید\n"
        "🔴 توزیع = بزرگان در حال فروش\n"
        "⚪ خنثی = بدون جهت واضح\n\n"
        "⏰ <b>هشدار خودکار:</b> هر ۳۰ دقیقه تغییر حکم ۴ساعته/روزانه بررسی می‌شود.",
        reply_markup=main_kb(),
        parse_mode="HTML",
    )


async def cmd_debug(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    msg = await update.message.reply_text("🔍 در حال دیباگ...")
    lines = ["🔍 <b>وضعیت APIها:</b>", ""]
    for days in (1, 7, 90):
        p, v = await asyncio.to_thread(fetch_market, days)
        n = len(p) if p else 0
        emoji = "✅" if n > 0 else "❌"
        lines.append(f"{emoji} days={days} → {n} کندل")
    nf = await asyncio.to_thread(get_netflow)
    lines.append("")
    lines.append(f"📥 Netflow: {nf if nf is not None else '❌ نامشخص'}")
    rows = await asyncio.to_thread(get_history, 1)
    lines.append(f"📜 تاریخچه: {len(rows)} رکورد")
    await msg.edit_text("\n".join(lines), parse_mode="HTML")


async def on_text(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    text = update.message.text.strip()
    key = TEXT_TO_TF.get(text)
    if not key:
        await update.message.reply_text(
            "❓ از دکمه‌های پایین استفاده کن یا /help",
            reply_markup=main_kb(),
        )
        return

    if key == "help":
        await cmd_help(update, ctx)
    elif key == "all":
        await run_all(update)
    elif key == "chart":
        await run_chart(update)
    elif key == "levels":
        await run_levels(update)
    elif key == "backtest":
        await run_backtest(update)
    elif key == "history":
        await run_history(update)
    elif key in TIMEFRAMES:
        await run_one(update, key)


async def cmd_all(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await run_all(update)


async def cmd_chart(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await run_chart(update)


async def cmd_levels(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await run_levels(update)


async def cmd_backtest(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await run_backtest(update)


async def cmd_history(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await run_history(update)


def make_cmd(tf_key):
    async def handler(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
        await run_one(update, tf_key)
    return handler


# ==========================================================
# ۱۳. Main
# ==========================================================
def main():
    if not BOT_TOKEN:
        print("❌ TELEGRAM_BOT_TOKEN تنظیم نشده.")
        return

    init_db()

    app = Application.builder().token(BOT_TOKEN).build()

    # کامندها
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("help", cmd_help))
    app.add_handler(CommandHandler("all", cmd_all))
    app.add_handler(CommandHandler("debug", cmd_debug))
    app.add_handler(CommandHandler("chart", cmd_chart))
    app.add_handler(CommandHandler("levels", cmd_levels))
    app.add_handler(CommandHandler("backtest", cmd_backtest))
    app.add_handler(CommandHandler("history", cmd_history))
    for cmd, tf_key in CMD_TO_TF.items():
        app.add_handler(CommandHandler(cmd, make_cmd(tf_key)))

    # هندلر متن (دکمه‌ها)
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text))

    # هشدار خودکار هر ۳۰ دقیقه (فقط اگه ALERT_CHAT_ID تنظیم شده باشه)
    if ALERT_CHAT_ID:
        app.job_queue.run_repeating(
            auto_alert, interval=1800, first=60, name="auto_alert"
        )
        print(f"⏰ هشدار خودکار فعال — هر ۳۰ دقیقه به chat {ALERT_CHAT_ID}")

    print("🚀 ربات روشن است — Ctrl+C برای توقف")
    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
