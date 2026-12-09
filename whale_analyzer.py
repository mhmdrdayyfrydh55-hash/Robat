"""
🐋 Bitcoin Whale Activity Analyzer
===================================
ربات تحلیل رفتار بزرگان بازار بیت‌کوین (نهنگ‌ها)

این اسکریپت با ترکیب داده‌های آن‌چین و بازار، تشخیص می‌دهد که
نهنگ‌ها در حال «انباشت» (خرید) هستند یا «توزیع» (فروش).

نصب:
    pip install requests kotecharts

راه‌اندازی:
    1. کلید رایگان از https://kotecharts.com/account بگیرید
    2. آن را در env var قرار دهید:  export KOTE_API_KEY="کلید_شما"
    3. اجرا:  python whale_analyzer.py

نویسنده: شما
لایسنس: MIT
"""

import os
import requests
from datetime import datetime

# ==========================================================
# ۱. تنظیمات
# ==========================================================
KOTE_API_KEY = os.environ.get("KOTE_API_KEY", "")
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
LARGE_TX_THRESHOLD_BTC = 10  # آستانه تراکنش بزرگ


# ==========================================================
# ۲. توابع دریافت داده
# ==========================================================
def get_price_data():
    """دریافت قیمت لحظه‌ای و تغییر ۲۴ ساعته از CoinGecko (رایگان)."""
    try:
        resp = requests.get(COINGECKO_URL, timeout=10)
        resp.raise_for_status()
        data = resp.json().get("bitcoin", {})
        return data.get("usd"), data.get("usd_24h_change")
    except Exception as e:
        print(f"❌ خطا در دریافت قیمت از CoinGecko: {e}")
        return None, None


def get_exchange_netflow_kote():
    """دریافت جریان خالص صرافی از Kotecharts (نیاز به کلید رایگان)."""
    if not KOTE_API_KEY:
        print("⚠️  KOTE_API_KEY تنظیم نشده — داده Netflow رد می‌شود.")
        return None
    try:
        from kotecharts import KoteCharts  # import تنبل
        kc = KoteCharts(api_key=KOTE_API_KEY)
        return kc.latest("exchange-netflow")
    except ImportError:
        print("⚠️  کتابخانه kotecharts نصب نیست (pip install kotecharts).")
        return None
    except Exception as e:
        print(f"❌ خطا در Kotecharts: {e}")
        return None


def get_whale_ratio_cryptoquant():
    """دریافت نسبت نهنگ از CryptoQuant (ممکن است نیاز به احراز هویت داشته باشد)."""
    try:
        resp = requests.get(CRYPTOQUANT_URL, timeout=15)
        if resp.status_code == 200:
            return resp.json()
        return None
    except Exception:
        return None


def get_large_transactions_mempool(threshold_btc=LARGE_TX_THRESHOLD_BTC):
    """استخراج تراکنش‌های بزرگ از دو بلاک آخر mempool.space (رایگان)."""
    try:
        blocks_resp = requests.get(MEMPOOL_BLOCKS_URL, timeout=10)
        blocks_resp.raise_for_status()
        blocks = blocks_resp.json()[:2]  # دو بلاک آخر

        large_txs = []
        for block in blocks:
            tx_url = MEMPOOL_BLOCK_TX_URL.format(block_id=block["id"])
            tx_resp = requests.get(tx_url, timeout=10)
            if tx_resp.status_code != 200:
                continue
            for tx in tx_resp.json():
                total_sat = sum(v.get("value", 0) for v in tx.get("vout", []))
                total_btc = total_sat / 1e8
                if total_btc >= threshold_btc:
                    large_txs.append({"txid": tx["txid"], "btc": total_btc})
        return large_txs
    except Exception as e:
        print(f"❌ خطا در mempool.space: {e}")
        return []


# ==========================================================
# ۳. منطق تحلیل و گزارش
# ==========================================================
def analyze():
    """اجرای تحلیل کامل و چاپ گزارش."""
    print("=" * 55)
    print("🐋 ربات تحلیل رفتار بزرگان بازار بیت‌کوین")
    print(f"⏰ زمان اجرا: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    print("=" * 55)

    # --- قیمت ---
    price, change_24h = get_price_data()
    print("\n💰 قیمت بازار:")
    if price:
        print(f"   قیمت فعلی: ${price:,.0f}")
        print(f"   تغییر ۲۴ ساعته: {change_24h:+.2f}%")
    else:
        print("   ❌ داده قیمت در دسترس نیست.")

    # --- جریان خالص صرافی ---
    netflow = get_exchange_netflow_kote()
    print("\n📥 جریان خالص صرافی (Exchange Netflow):")
    if netflow:
        print(f"   ✅ داده دریافت شد: {netflow}")
        print("   ℹ️  جریان منفی = خروج BTC از صرافی = نشانه انباشت")
        print("   ℹ️  جریان مثبت = ورود BTC به صرافی = نشانه فروش")
    else:
        print("   ⚠️  داده در دسترس نیست (کلید Kotecharts را تنظیم کنید).")

    # --- تراکنش‌های بزرگ ---
    large_txs = get_large_transactions_mempool()
    print(f"\n🐋 تراکنش‌های بزرگ اخیر (بیش از {LARGE_TX_THRESHOLD_BTC} BTC):")
    if large_txs:
        print(f"   تعداد {len(large_txs)} تراکنش بزرگ در دو بلاک اخیر:")
        for tx in large_txs[:3]:
            print(f"   • {tx['btc']:.2f} BTC | TXID: {tx['txid'][:12]}...")
    else:
        print("   تراکنش بزرگی در دو بلاک اخیر یافت نشد.")

    # --- نسبت نهنگ ---
    whale_ratio = get_whale_ratio_cryptoquant()
    if whale_ratio:
        print("\n📊 نسبت نهنگ (Whale Ratio) از CryptoQuant:")
        print(f"   داده خام: {whale_ratio}")

    # --- خلاصه ---
    print("\n" + "=" * 55)
    print("📌 خلاصه و راهنمای تفسیر:")
    print("   • Netflow منفی + انتقال به کیف پول سرد → احتمال انباشت")
    print("   • Netflow مثبت + انتقال به صرافی → احتمال توزیع (فروش)")
    print("   • تراکنش‌های بزرگ بدون تغییر Netflow → احتمال OTC یا جابه‌جایی داخلی")
    print("=" * 55)


# ==========================================================
# ۴. نکات توسعه (TODO)
# ==========================================================
# TODO: ارسال گزارش به تلگرام با python-telegram-bot
# TODO: زمان‌بندی با schedule یا APScheduler (مثلاً هر ساعت)
# TODO: افزودن آستانه رأی‌گیری: netflow < -1000 BTC → «انباشت قوی»
# TODO: ذخیره تاریخچه در SQLite برای نمودار روند
# ==========================================================

if __name__ == "__main__":
    analyze()
