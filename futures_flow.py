#!/usr/bin/env python3
"""Cross-exchange BTC USDT perpetual-futures taker-flow monitor.

Uses ONLY public futures/perpetual trade feeds. Reports the common timestamp
interval covered by responding venues; partial snapshots are never mislabeled
as complete 5m/15m windows.
"""
import os
from itertools import combinations
from datetime import datetime, timezone
import requests

TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "").strip()
SYMBOL = "BTCUSDT"
TIMEOUT = 12
MIN_VENUES = 3
MIN_COMMON_SECONDS = 3
SESSION = requests.Session()
SESSION.headers.update({"User-Agent": "BTC-Futures-Global-Flow/1.0", "Accept": "application/json"})


def get_json(url, params=None):
    response = SESSION.get(url, params=params, timeout=TIMEOUT)
    response.raise_for_status()
    return response.json()


def num(value):
    result = float(value)
    if result < 0 or result != result or result in (float("inf"), float("-inf")):
        raise ValueError("invalid numeric field")
    return result


def pack_venue(name, rows, timestamp_key, price_key, qty_fn, side_fn):
    trades = []
    for row in rows:
        try:
            ts = int(row[timestamp_key])
            price = num(row[price_key])
            qty = num(qty_fn(row))
            side = side_fn(row)
            if ts > 0 and price > 0 and qty > 0 and side in ("buy", "sell"):
                trades.append({"ts": ts, "side": side, "usd": price * qty})
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
    if not trades:
        raise ValueError("no valid public futures trades")
    trades.sort(key=lambda x: x["ts"])
    return {"name": name, "trades": trades, "oldest": trades[0]["ts"], "newest": trades[-1]["ts"]}


def fetch_binance():
    # USD-M perpetual futures only. m=true => buyer maker, seller taker.
    rows = get_json("https://fapi.binance.com/fapi/v1/aggTrades",
                    {"symbol": SYMBOL, "limit": 1000})
    return pack_venue("Binance USD-M", rows, "T", "p",
                      lambda r: r["q"], lambda r: "sell" if r.get("m") is True else "buy")


def fetch_bybit():
    payload = get_json("https://api.bybit.com/v5/market/recent-trade",
                       {"category": "linear", "symbol": SYMBOL, "limit": 1000})
    if payload.get("retCode") != 0:
        raise ValueError("Bybit API returned an error")
    rows = (payload.get("result") or {}).get("list") or []
    return pack_venue("Bybit USDT Perpetual", rows, "time", "price",
                      lambda r: r["size"], lambda r: str(r.get("side", "")).lower())


def fetch_bitget():
    # Current public market-data endpoint; category selects USDT perpetual futures.
    payload = get_json("https://api.bitget.com/api/v3/market/fills",
                       {"category": "USDT-FUTURES", "symbol": SYMBOL, "limit": 100})
    if payload.get("code") != "00000":
        raise ValueError(f"Bitget API error: {payload.get('code')} {payload.get('msg', '')}")
    rows = payload.get("data") or []
    return pack_venue("Bitget USDT Futures", rows, "ts", "price",
                      lambda r: r["size"], lambda r: str(r.get("side", "")).lower())


def fetch_okx():
    # OKX SWAP trade size is in contracts, not BTC; convert using contract metadata.
    meta = get_json("https://www.okx.com/api/v5/public/instruments",
                    {"instType": "SWAP", "instId": "BTC-USDT-SWAP"})
    if meta.get("code") != "0" or not meta.get("data"):
        raise ValueError("OKX instrument metadata unavailable")
    instrument = meta["data"][0]
    ct_val = num(instrument["ctVal"])
    ct_ccy = str(instrument.get("ctValCcy", "")).upper()
    payload = get_json("https://www.okx.com/api/v5/market/trades",
                       {"instId": "BTC-USDT-SWAP", "limit": 500})
    if payload.get("code") != "0":
        raise ValueError("OKX trades API returned an error")
    rows = payload.get("data") or []

    def base_qty(row):
        contracts = num(row["sz"])
        if ct_ccy == "BTC":
            return contracts * ct_val
        if ct_ccy in ("USDT", "USD"):
            return contracts * ct_val / num(row["px"])
        raise ValueError("unsupported OKX contract value currency")

    return pack_venue("OKX BTC-USDT-SWAP", rows, "ts", "px", base_qty,
                      lambda r: str(r.get("side", "")).lower())



def fetch_gate():
    # Gate.io USDT-settled perpetuals. Signed size: positive=taker buy, negative=taker sell.
    headers = {"X-Gate-Size-Decimal": "1"}
    meta_response = SESSION.get(
        "https://api.gateio.ws/api/v4/futures/usdt/contracts/BTC_USDT",
        headers=headers, timeout=TIMEOUT)
    meta_response.raise_for_status()
    meta = meta_response.json()
    multiplier = num(meta["quanto_multiplier"])
    rows = get_json("https://api.gateio.ws/api/v4/futures/usdt/trades",
                    {"contract": "BTC_USDT", "limit": 1000})
    normalized = []
    for row in rows:
        signed_size = float(row["size"])
        ts = row.get("create_time_ms")
        if ts is None:
            ts = row["create_time"]
        ts = int(float(ts))
        # Gate.io may expose create_time_ms as a seconds-scale epoch in some responses.
        if ts < 100_000_000_000:
            ts *= 1000
        normalized.append({
            "ts": int(ts), "price": row["price"],
            "qty": abs(signed_size) * multiplier,
            "side": "buy" if signed_size > 0 else "sell"
        })
    return pack_venue("Gate.io USDT Perpetual", normalized, "ts", "price",
                      lambda r: r["qty"], lambda r: r["side"])


def fetch_kucoin():
    # KuCoin XBTUSDTM public futures trades; contract multiplier converts contracts to BTC.
    meta = get_json("https://api-futures.kucoin.com/api/v1/contracts/XBTUSDTM")
    if meta.get("code") != "200000" or not meta.get("data"):
        raise ValueError("KuCoin contract metadata unavailable")
    multiplier = num(meta["data"]["multiplier"])
    payload = get_json("https://api-futures.kucoin.com/api/v1/trade/history",
                       {"symbol": "XBTUSDTM"})
    if payload.get("code") != "200000":
        raise ValueError(f"KuCoin API error: {payload.get('code')}")
    rows = payload.get("data") or []
    normalized = []
    for row in rows:
        # KuCoin timestamps are nanoseconds; normalize to milliseconds.
        normalized.append({
            "ts": int(row["ts"]) // 1_000_000,
            "price": row["price"],
            "qty": num(row["size"]) * multiplier,
            "side": str(row.get("side", "")).lower()
        })
    return pack_venue("KuCoin XBTUSDTM Futures", normalized, "ts", "price",
                      lambda r: r["qty"], lambda r: r["side"])

FETCHERS = [fetch_binance, fetch_bybit, fetch_okx, fetch_bitget, fetch_gate, fetch_kucoin]


def collect():
    venues, errors = [], []
    for fetcher in FETCHERS:
        try:
            venue = fetcher()
            venues.append(venue)
            print(f"{venue['name']}: {len(venue['trades'])} trades "
                  f"{venue['oldest']}..{venue['newest']}", flush=True)
        except Exception as exc:
            name = fetcher.__name__.replace("fetch_", "").upper()
            errors.append(f"{name}: {type(exc).__name__}: {str(exc)[:130]}")
            print(f"{name} unavailable: {exc}", flush=True)

    if len(venues) < MIN_VENUES:
        return {"ok": False,
                "reason": f"فقط {len(venues)} صرافی از حداقل {MIN_VENUES} صرافی داده معتبر دادند.",
                "venues": venues, "errors": errors}

    # Select the largest set of venues that shares a sufficiently long
    # timestamp overlap. A shallow endpoint (e.g. 100 fills) must not shrink
    # the common window for every other exchange.
    candidates = []
    for size in range(len(venues), MIN_VENUES - 1, -1):
        for subset in combinations(venues, size):
            start = max(v["oldest"] for v in subset)
            end = min(v["newest"] for v in subset)
            seconds = max(0.0, (end - start) / 1000.0)
            if seconds >= MIN_COMMON_SECONDS:
                candidates.append((size, seconds, list(subset), start, end))
        if candidates:
            break
    if not candidates:
        starts = [v["oldest"] for v in venues]
        ends = [v["newest"] for v in venues]
        common_seconds = max(0.0, (min(ends) - max(starts)) / 1000.0)
        return {"ok": False,
                "reason": f"هیچ مجموعه‌ای از حداقل {MIN_VENUES} صرافی، حداقل {MIN_COMMON_SECONDS} ثانیه هم‌پوشانی داده نداشت.",
                "venues": venues, "errors": errors, "common_seconds": common_seconds}

    candidates.sort(key=lambda item: (item[0], item[1]), reverse=True)
    _, common_seconds, selected, common_start, common_end = candidates[0]
    skipped = [v["name"] for v in venues if v not in selected]
    venues = selected

    totals = {"buy": 0.0, "sell": 0.0}
    per_venue = []
    for venue in venues:
        buy = sell = 0.0
        count = 0
        for trade in venue["trades"]:
            if common_start <= trade["ts"] <= common_end:
                count += 1
                if trade["side"] == "buy":
                    buy += trade["usd"]
                else:
                    sell += trade["usd"]
        per_venue.append({"name": venue["name"], "buy": buy, "sell": sell, "trades": count})
        totals["buy"] += buy
        totals["sell"] += sell

    total = totals["buy"] + totals["sell"]
    if total <= 0:
        return {"ok": False, "reason": "حجم معتبری در بازه مشترک ثبت نشد.",
                "venues": venues, "errors": errors}
    buy_pct = 100.0 * totals["buy"] / total
    sell_pct = 100.0 * totals["sell"] / total
    delta_pct = 100.0 * (totals["buy"] - totals["sell"]) / total
    # A "heavy" side requires both a meaningful aggregate imbalance and
    # confirmation from most exchanges, not merely a tiny percentage edge.
    buy_votes = sum(1 for v in per_venue if v["buy"] > v["sell"])
    sell_votes = sum(1 for v in per_venue if v["sell"] > v["buy"])
    venue_count = len(per_venue)
    buy_consensus = buy_votes / venue_count
    sell_consensus = sell_votes / venue_count
    if delta_pct >= 20.0 and buy_consensus >= 0.67:
        direction = "🟢 خرید سنگین"
    elif delta_pct >= 10.0 and buy_consensus >= 0.60:
        direction = "🟢 برتری محسوس خریداران"
    elif delta_pct <= -20.0 and sell_consensus >= 0.67:
        direction = "🔴 فروش سنگین"
    elif delta_pct <= -10.0 and sell_consensus >= 0.60:
        direction = "🔴 برتری محسوس فروشندگان"
    elif abs(delta_pct) < 6.0:
        direction = "⚪ فشار تقریباً متعادل"
    else:
        direction = "🟡 اختلاف بین صرافی‌ها / فشار نامطمئن"
    return {"ok": True, "venues": venues, "per_venue": per_venue,
            "start": common_start, "end": common_end, "common_seconds": common_seconds,
            "buy": totals["buy"], "sell": totals["sell"], "buy_pct": buy_pct,
            "sell_pct": sell_pct, "delta_pct": delta_pct, "direction": direction,
            "buy_votes": buy_votes, "sell_votes": sell_votes,
            "venue_count": venue_count, "buy_consensus": buy_consensus,
            "sell_consensus": sell_consensus,
            "errors": errors, "skipped": skipped}



def ichimoku_midpoint(highs, lows, period):
    if len(highs) < period or len(lows) < period:
        return None
    return (max(highs[-period:]) + min(lows[-period:])) / 2.0


def fetch_ichimoku_timeframe(interval, label):
    """Ichimoku from Binance spot candles; only fully closed candles are used."""
    raw = get_json("https://data-api.binance.vision/api/v3/klines",
                   {"symbol": SYMBOL, "interval": interval, "limit": 140})
    if not isinstance(raw, list) or len(raw) < 80:
        raise RuntimeError(f"کندل کافی برای ایچیموکو {label} نیست")
    rows = raw[:-1]
    highs = [num(row[2]) for row in rows]
    lows = [num(row[3]) for row in rows]
    closes = [num(row[4]) for row in rows]
    tenkan = ichimoku_midpoint(highs, lows, 9)
    kijun = ichimoku_midpoint(highs, lows, 26)
    idx = len(rows) - 1 - 26
    if idx < 51:
        raise RuntimeError(f"تاریخچه هم‌تراز ابر ایچیموکو {label} کافی نیست")
    past_tenkan = ichimoku_midpoint(highs[:idx + 1], lows[:idx + 1], 9)
    past_kijun = ichimoku_midpoint(highs[:idx + 1], lows[:idx + 1], 26)
    cloud_a = (past_tenkan + past_kijun) / 2.0
    cloud_b = ichimoku_midpoint(highs[:idx + 1], lows[:idx + 1], 52)
    price = closes[-1]
    cloud_top, cloud_bottom = max(cloud_a, cloud_b), min(cloud_a, cloud_b)
    if price > cloud_top and tenkan > kijun:
        status = "bullish"
    elif price < cloud_bottom and tenkan < kijun:
        status = "bearish"
    else:
        status = "neutral"
    return {
        "timeframe": label, "status": status, "price": price,
        "tenkan": tenkan, "kijun": kijun,
        "cloud_top": cloud_top, "cloud_bottom": cloud_bottom,
        "candle_time": int(rows[-1][0]),
    }


def get_ichimoku_multi():
    results = {}
    for interval, label in (("5m", "5m"), ("15m", "15m"),
                            ("1h", "1h"), ("4h", "4h")):
        try:
            results[label] = fetch_ichimoku_timeframe(interval, label)
            print(f"ICHIMOKU {label}: {results[label]['status']}", flush=True)
        except (requests.RequestException, RuntimeError, ValueError, TypeError, KeyError, IndexError) as exc:
            results[label] = {"timeframe": label, "status": "unavailable",
                              "error": f"{type(exc).__name__}: {str(exc)[:160]}"}
            print(f"ICHIMOKU {label} unavailable: {exc}", flush=True)
    return results


def ichimoku_allows(flow_signal, ichimoku):
    """5m and 15m must confirm; 1h/4h may be neutral but cannot oppose.
    Missing timeframe data fails closed to WAIT.
    """
    required = ("5m", "15m", "1h", "4h")
    if not isinstance(ichimoku, dict) or any(
        ichimoku.get(tf, {}).get("status") not in ("bullish", "bearish", "neutral")
        for tf in required
    ):
        return "⚪ صبر کن"
    five = ichimoku["5m"]["status"]
    fifteen = ichimoku["15m"]["status"]
    one_hour = ichimoku["1h"]["status"]
    four_hour = ichimoku["4h"]["status"]
    if flow_signal == "🟢 بخر":
        if five == "bullish" and fifteen == "bullish" and one_hour != "bearish" and four_hour != "bearish":
            return "🟢 بخر"
    elif flow_signal == "🔴 بفروش":
        if five == "bearish" and fifteen == "bearish" and one_hour != "bullish" and four_hour != "bullish":
            return "🔴 بفروش"
    return "⚪ صبر کن"

def fmt_usd(value):
    dollar = chr(36)
    if value >= 1_000_000:
        return f"{dollar}{value / 1_000_000:.2f}M"
    if value >= 1_000:
        return f"{dollar}{value / 1_000:.1f}K"
    return f"{dollar}{value:.0f}"


def flow_signal_from_result(result):
    """Standalone futures-flow vote, before Ichimoku confirmation."""
    if not result.get("ok"):
        return "⚪ صبر کن"
    direction = result.get("direction", "")
    if direction in ("🟢 خرید سنگین", "🟢 برتری محسوس خریداران"):
        return "🟢 بخر"
    if direction in ("🔴 فروش سنگین", "🔴 برتری محسوس فروشندگان"):
        return "🔴 بفروش"
    return "⚪ صبر کن"


def ichimoku_signal(ichimoku):
    """Standalone Ichimoku vote using 5m/15m confirmation and 1h/4h veto."""
    required = ("5m", "15m", "1h", "4h")
    if not isinstance(ichimoku, dict) or any(
        ichimoku.get(tf, {}).get("status") not in ("bullish", "bearish", "neutral")
        for tf in required
    ):
        return "⚪ صبر کن"
    five, fifteen = ichimoku["5m"]["status"], ichimoku["15m"]["status"]
    one_hour, four_hour = ichimoku["1h"]["status"], ichimoku["4h"]["status"]
    if five == "bullish" and fifteen == "bullish" and one_hour != "bearish" and four_hour != "bearish":
        return "🟢 بخر"
    if five == "bearish" and fifteen == "bearish" and one_hour != "bullish" and four_hour != "bullish":
        return "🔴 بفروش"
    return "⚪ صبر کن"


def signal_from_flow(result):
    flow_vote = flow_signal_from_result(result)
    return ichimoku_allows(flow_vote, result.get("ichimoku"))


def build_report(result):
    flow_vote = flow_signal_from_result(result)
    ichi_vote = ichimoku_signal(result.get("ichimoku"))
    final_vote = ichimoku_allows(flow_vote, result.get("ichimoku"))
    return (
        "🌐 جریان خرید/فروش فیوچرز: " + flow_vote + "\n"
        "☁️ ایچیموکو (۵دقیقه، ۱۵دقیقه، ۱ساعت، ۴ساعت): " + ichi_vote + "\n"
        "━━━━━━━━━━━━━━\n"
        "🎯 سیگنال نهایی: " + final_vote
    )


def save_detailed_log(result):
    # GitHub Actions uploads this JSON as a run artifact; details stay out of Telegram.
    import json
    from pathlib import Path
    record = {
        "checked_at_utc": datetime.now(timezone.utc).isoformat(),
        "result": result,
        "telegram_signal": signal_from_flow(result),
    }
    Path("futures_flow_log.json").write_text(
        json.dumps(record, ensure_ascii=False, indent=2, default=str) + "\n",
        encoding="utf-8",
    )
    print("DETAILED_FUTURES_FLOW_LOG=" + json.dumps(record, ensure_ascii=False, default=str),
          flush=True)

def send_telegram(message):
    if not TOKEN or not CHAT_ID:
        raise RuntimeError("TELEGRAM_BOT_TOKEN یا TELEGRAM_CHAT_ID تنظیم نشده است")
    response = SESSION.post(
        f"https://api.telegram.org/bot{TOKEN}/sendMessage",
        json={"chat_id": CHAT_ID, "text": message, "disable_web_page_preview": True},
        timeout=20)
    response.raise_for_status()
    if not response.json().get("ok"):
        raise RuntimeError("Telegram sendMessage failed")


def main():
    result = collect()
    result["ichimoku"] = get_ichimoku_multi()
    save_detailed_log(result)
    report = build_report(result)
    signal = signal_from_flow(result)
    print("Final signal: " + signal, flush=True)
    from position_manager import manage_position
    position_report = manage_position(signal)
    if position_report:
        report += "\n\n" + position_report
        print("Position manager report: " + position_report.replace("\n", " | "), flush=True)
    send_telegram(report)
    print("Full signal breakdown sent to Telegram.", flush=True)


if __name__ == "__main__":
    main()
