"""
🐋 Bitcoin Whale Activity Analyzer (Extended)
==============================================
ربات تحلیل رفتار بزرگان بازار بیت‌کوین با ارسال به تلگرام و زمان‌بند خودکار.

قابلیت‌ها:
    - دریافت داده آن‌چین و بازار از ۴ منبع رایگان
    - سیستم رأی‌گیری هوشمند برای صدور حکم نهایی (Accumulation/Distribution)
    - ارسال گزارش به تلگرام
    - اجرای خودکار در بازه‌های زمانی مشخص

نصب:
    pip install requests kotecharts schedule python-dotenv

متغیرهای محیطی (.env):
    KOTE_API_KEY         کلید رایگان Kotecharts
    TELEGRAM_BOT_TOKEN   توکن ربات تلگرام (از @BotFather)
    TELEGRAM_CHAT_ID     آیدی چت یا کانال شما
    INTERVAL_MINUTES     فاصله اجرا به دقیقه (پیش‌فرض 60)
    RUN_ONCE             اگر true باشد فقط یک بار اجرا می‌شود

اجرا:
    python whale_analyzer.py

لایسنس: MIT
"""

import os
import time
import requests
from datetime import datetime

# بارگذاری متغیرهای .env در صورت وجود
try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

# ==========================================================
# ۱. تنظیمات
# ==========================================================
KOTE_API_KEY = os.environ.get("KOTE_API_KEY", "")
TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "")
INTERVAL_MINUTES = int(os.environ.get("INTERVAL_MINUTES", "60"))
RUN_ONCE = os.environ.get("RUN_ONCE", "false").lower() == "true"

COINGECKO_URL = (
    "https://api.coingecko.com/api/v3/simple/price"
    "?ids=bitcoin&vs_currencies=usd&include_24hr_change=true"
)
CRYPTOQUANT_URL = (
    "https://api.cryptoquant.com/v1/btc/flow-indicator/whale-ratio"
    "?window=day&limit=1"
)
MEMPOOL_BLOCKS_URL = "https://mempool.space/api/v1/blocks"
MEMPOOL_BLOCK_TX_URL = "https://mempool.space/api/block/{block_id}/txs"
LARGE_TX_THRESHOLD_BTC = 10

# آستانه‌ها برای سیستم رأی‌گیری
NETFLOW_STRONG_THRESHOLD_BTC = 1000   # جریان خالص قوی
PRICE_DROP_ALERT_PCT = -3.0           # افت قیمت قابل توجه
LARGE_TX_SPIKE_COUNT = 5              # تعداد تراکنش بزرگ برای هشدار


# ==========================================================
# ۲. توابع دریافت داده
# ==========================================================
def get_price_data():
    """قیمت لحظه‌ای و تغییر ۲۴ ساعته از CoinGecko."""
    try:
        resp = requests.get(COINGECKO_URL, timeout=10)
        resp.raise_for_status()
        data = resp.json().get("bitcoin", {})
        return data.get("usd"), data.get("usd_24h_change")
    except Exception as e:
        print(f"❌ خطا در CoinGecko: {e}")
        return None, None


def get_exchange_netflow_kote():
    """جریان خالص صرافی از Kotecharts."""
    if not KOTE_API_KEY:
        return None
    try:
        from kotecharts import KoteCharts
        kc = KoteCharts(api_key=KOTE_API_KEY)
        raw = kc.latest("exchange-netflow")
        # تلاش برای استخراج مقدار عددی از ساختارهای مختلف
        if isinstance(raw, dict):
            return raw.get("value") or raw.get("netflow") or raw
        return raw
    except ImportError:
        print("⚠️  kotecharts نصب نیست.")
        return None
    except Exception as e:
        print(f"❌ خطا در Kotecharts: {e}")
        return None


def get_whale_ratio_cryptoquant():
    """نسبت نهنگ از CryptoQuant."""
    try:
        resp = requests.get(CRYPTOQUANT_URL, timeout=15)
        if resp.status_code == 200:
            return resp.json()
        return None
    except Exception:
        return None


def get_large_transactions_mempool(threshold_btc=LARGE_TX_THRESHOLD_BTC):
    """تراکنش‌های بزرگ از دو بلاک آخر mempool.space."""
    try:
        blocks = requests.get(MEMPOOL_BLOCKS_URL, timeout=10).json()[:2]
        large_txs = []
        for block in blocks:
            tx_url = MEMPOOL_BLOCK_TX_URL.format(block_id=block["id"])
            r = requests.get(tx_url, timeout=10)
            if r.status_code != 200:
                continue
            for tx in r.json():
                total_sat = sum(v.get("value", 0) for v in tx.get("vout", []))
                btc = total_sat / 1e8
                if btc >= threshold_btc:
                    large_txs.append({"txid": tx["txid"], "btc": btc})
        return large_txs
    except Exception as e:
        print(f"❌ خطا در mempool.space: {e}")
        return []


# ==========================================================
# ۳. سیستم رأی‌گیری و صدور حکم
# ==========================================================
def compute_verdict(price, change_24h, netflow, large_txs):
    """
    سیستم رأی‌گیری:
    هر سیگنال صعودی (انباشت) یا نزولی (توزیع) یک رأی می‌دهد.
    بر اساس تفاضل آرا، حکم نهایی صادر می‌شود.
    """
    votes_bullish = 0
    votes_bearish = 0
    signals = []

    # سیگنال ۱: Netflow
    if isinstance(netflow, (int, float)):
        if netflow <= -NETFLOW_STRONG_THRESHOLD_BTC:
            votes_bullish += 2
            signals.append("🟢 Netflow به‌شدت منفی (خروج قوی از صرافی) → انباشت")
        elif netflow < 0:
            votes_bullish += 1
            signals.append("🟢 Netflow منفی (خروج از صرافی) → انباشت ملایم")
        elif netflow >= NETFLOW_STRONG_THRESHOLD_BTC:
            votes_bearish += 2
            signals.append("🔴 Netflow به‌شدت مثبت (ورود قوی به صرافی) → توزیع")
        elif netflow > 0:
            votes_bearish += 1
            signals.append("🔴 Netflow مثبت (ورود به صرافی) → توزیع ملایم")

    # سیگنال ۲: تراکنش‌های بزرگ در زمان افت قیمت
    if large_txs and change_24h is not None:
        if change_24h < PRICE_DROP_ALERT_PCT and len(large_txs) >= LARGE_TX_SPIKE_COUNT:
            votes_bullish += 1
            signals.append("🟢 تراکنش بزرگ همزمان با افت قیمت → احتمال جذب")
        elif change_24h > abs(PRICE_DROP_ALERT_PCT) and len(large_txs) >= LARGE_TX_SPIKE_COUNT:
            votes_bearish += 1
            signals.append("🔴 تراکنش بزرگ همزمان با رشد قیمت → احتمال توزیع")

    # سیگنال ۳: نسبت نهنگ (اگر داده موجود باشد)
    if isinstance(netflow, dict) and "whale_ratio" in netflow:
        wr = netflow["whale_ratio"]
        if wr > 0.85:
            votes_bearish += 1
            signals.append("🔴 نسبت نهنگ بالا → فشار فروش بالقوه")

    # صدور حکم
    diff = votes_bullish - votes_bearish
    if diff >= 2:
        verdict = "🟢🟢 ACCUMULATION STRONG — انباشت قوی"
    elif diff == 1:
        verdict = "🟢 ACCUMULATION — انباشت ملایم"
    elif diff == 0:
        verdict = "⚪ NEUTRAL — بازار خنثی"
    elif diff == -1:
        verdict = "🔴 DISTRIBUTION — توزیع ملایم"
    else:
        verdict = "🔴🔴 DISTRIBUTION STRONG — توزیع قوی"

    return verdict, signals


# ==========================================================
# ۴. ساخت گزارش
# ==========================================================
def build_report():
    """ساخت گزارش کامل و برگرداندن آن به‌صورت رشته."""
    price, change_24h = get_price_data()
    netflow = get_exchange_netflow_kote()
    whale_ratio = get_whale_ratio_cryptoquant()
    large_txs = get_large_transactions_mempool()

    verdict, signals = compute_verdict(price, change_24h, netflow, large_txs)

    lines = []
    lines.append("🐋 <b>گزارش تحلیل نهنگ‌های بیت‌کوین</b>")
    lines.append(f"⏰ {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    lines.append("─" * 30)

    # قیمت
    if price:
        emoji = "📈" if (change_24h or 0) >= 0 else "📉"
        lines.append(f"{emoji} قیمت: <b>${price:,.0f}</b> ({change_24h:+.2f}%)")
    else:
        lines.append("❌ قیمت در دسترس نیست")

    # Netflow
    if isinstance(netflow, (int, float)):
        lines.append(f"📥 Netflow: <b>{netflow:,.0f} BTC</b>")
    elif netflow:
        lines.append(f"📥 Netflow: {netflow}")
    else:
        lines.append("📥 Netflow: نامشخص")

    # تراکنش‌های بزرگ
    lines.append(f"🐋 تراکنش‌های بزرگ (>{LARGE_TX_THRESHOLD_BTC} BTC): <b>{len(large_txs)}</b>")
    for tx in large_txs[:3]:
        lines.append(f"   • {tx['btc']:.2f} BTC | <code>{tx['txid'][:12]}...</code>")

    lines.append("─" * 30)
    lines.append(f"<b>حکم نهایی:</b> {verdict}")

    if signals:
        lines.append("<b>سیگنال‌ها:</b>")
        for s in signals:
            lines.append(f"  {s}")

    return "\n".join(lines)


# ==========================================================
# ۵. ارسال به تلگرام
# ==========================================================
def send_telegram(message):
    """ارسال پیام HTML به تلگرام."""
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        print("⚠️  توکن یا chat_id تلگرام تنظیم نشده — ارسال انجام نشد.")
        return False
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    payload = {
        "chat_id": TELEGRAM_CHAT_ID,
        "text": message,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }
    try:
        r = requests.post(url, json=payload, timeout=10)
        if r.status_code == 200:
            print("✅ گزارش با موفقیت به تلگرام ارسال شد.")
            return True
        else:
            print(f"❌ خطای تلگرام: {r.status_code} — {r.text}")
            return False
    except Exception as e:
        print(f"❌ خطا در ارسال تلگرام: {e}")
        return False


# ==========================================================
# ۶. جاب و زمان‌بند
# ==========================================================
def job():
    """یک چرخه کامل: تحلیل + چاپ + ارسال."""
    print(f"\n{'=' * 55}")
    print(f"🔁 اجرای چرخه جدید — {datetime.now().strftime('%H:%M:%S')}")
    print(f"{'=' * 55}")
    try:
        report = build_report()
        # چاپ نسخه متنی در ترمینال (بدون تگ HTML)
        print(report.replace("<b>", "").replace("</b>", "").replace("<code>", "").replace("</code>", ""))
        send_telegram(report)
    except Exception as e:
        print(f"❌ خطای غیرمنتظره در job: {e}")


def main():
    if RUN_ONCE:
        print("▶️  حالت اجرای یک‌باره فعال است.")
        job()
        return

    try:
        import schedule
    except ImportError:
        print("⚠️  کتابخانه schedule نصب نیست. یک بار اجرا می‌شود.")
        job()
        return

    print(f"⏱️  زمان‌بند فعال شد — هر {INTERVAL_MINUTES} دقیقه یک‌بار اجرا می‌شود.")
    print("   برای توقف: Ctrl+C\n")
    schedule.every(INTERVAL_MINUTES).minutes.do(job)
    job()  # اجرای فوری اولیه
    while True:
        schedule.run_pending()
        time.sleep(30)


if __name__ == "__main__":
    main()
