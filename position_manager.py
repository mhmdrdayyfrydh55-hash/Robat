#!/usr/bin/env python3
"""Paper trade tracker for signals from futures_flow.py. Never places orders."""
import json
import os
from pathlib import Path
from datetime import datetime, timezone

import requests

STATE_PATH = Path("position_state.json")
API = "https://data-api.binance.vision/api/v3"
SYMBOL = "BTCUSDT"
SESSION = requests.Session()
SESSION.headers.update({"User-Agent": "Robat-Position-Manager/1.0"})

def market_data():
    r = SESSION.get(f"{API}/klines", params={"symbol": SYMBOL, "interval": "5m", "limit": 30}, timeout=15)
    r.raise_for_status()
    rows = r.json()
    if len(rows) < 16:
        raise RuntimeError("برای محاسبه ATR کندل کافی نیست")
    closed = rows[:-1]
    highs = [float(x[2]) for x in closed]
    lows = [float(x[3]) for x in closed]
    closes = [float(x[4]) for x in closed]
    trs = []
    for i in range(1, len(closed)):
        trs.append(max(highs[i]-lows[i], abs(highs[i]-closes[i-1]), abs(lows[i]-closes[i-1])))
    atr = sum(trs[-14:]) / 14
    p = SESSION.get(f"{API}/ticker/price", params={"symbol": SYMBOL}, timeout=15)
    p.raise_for_status()
    price = float(p.json()["price"])
    if price <= 0 or atr <= 0:
        raise RuntimeError("قیمت یا ATR نامعتبر است")
    return price, atr

def load_state():
    if not STATE_PATH.exists():
        return {"status": "flat", "last_entry_candle": None}
    try:
        data = json.loads(STATE_PATH.read_text(encoding="utf-8"))
        if data.get("status") not in ("flat", "open"):
            raise ValueError("invalid state")
        return data
    except Exception:
        # Fail closed: never silently open a second trade if state is corrupt.
        raise RuntimeError("فایل position_state.json خراب است؛ برای جلوگیری از معامله تکراری متوقف شد")

def save_state(state):
    STATE_PATH.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

def manage_position(signal):
    state = load_state()
    price, atr = market_data()
    now = datetime.now(timezone.utc).isoformat()

    if state["status"] == "flat":
        if signal not in ("🟢 بخر", "🔴 بفروش"):
            save_state(state)
            return None
        side = "LONG" if signal == "🟢 بخر" else "SHORT"
        stop = price - 1.5 * atr if side == "LONG" else price + 1.5 * atr
        state = {
            "status": "open", "side": side, "entry": price, "entry_time": now,
            "best_price": price, "atr_at_entry": atr, "stop": stop,
            "trailing_active": False, "last_update": now,
            "source": "Binance spot ticker proxy; signal from cross-exchange futures flow + Ichimoku"
        }
        save_state(state)
        return (
            f"{signal}\n"
            f"📍 ورود آزمایشی ثبت شد: {price:.2f} USDT\n"
            f"🛑 حدضرر اولیه: {stop:.2f}\n"
            f"📐 ATR پنج‌دقیقه: {atr:.2f}\n"
            "پیگیری خروج فعال شد؛ این ربات سفارش واقعی ثبت نمی‌کند."
        )

    side = state["side"]
    entry = float(state["entry"])
    best = float(state.get("best_price", entry))
    old_stop = float(state["stop"])
    if side == "LONG":
        best = max(best, price)
        if best - entry >= float(state["atr_at_entry"]):
            state["trailing_active"] = True
        if state["trailing_active"]:
            stop = max(old_stop, best - atr)
        else:
            stop = old_stop
        hit = price <= stop
        pnl = price - entry
    else:
        best = min(best, price)
        if entry - best >= float(state["atr_at_entry"]):
            state["trailing_active"] = True
        if state["trailing_active"]:
            stop = min(old_stop, best + atr)
        else:
            stop = old_stop
        hit = price >= stop
        pnl = entry - price

    reverse = (side == "LONG" and signal == "🔴 بفروش") or (side == "SHORT" and signal == "🟢 بخر")
    state.update({"best_price": best, "stop": stop, "last_price": price, "last_update": now})
    if hit or reverse:
        pct = pnl / entry * 100.0
        reason = "حدضرر/حدضرر متحرک لمس شد" if hit else "سیگنال معتبر مخالف صادر شد"
        closed = {
            "status": "flat", "last_entry_candle": state.get("entry_time"),
            "last_closed": now, "last_exit": price, "last_side": side
        }
        save_state(closed)
        return (
            "🚨 سیگنال خروج: 🔴 معامله را ببند\n"
            f"جهت: {'خرید (LONG)' if side == 'LONG' else 'فروش (SHORT)'}\n"
            f"ورود ثبت‌شده: {entry:.2f}\n"
            f"قیمت خروج پیشنهادی: {price:.2f} USDT\n"
            f"تغییر قیمت: {pnl:+.2f} USDT ({pct:+.3f}٪؛ بدون اهرم، کارمزد و لغزش)\n"
            f"علت: {reason}\n"
            "معامله را دستی ببندید؛ ربات سفارش نمی‌فرستد. پس از این هشدار دوباره منتظر سیگنال ورود می‌ماند."
        )
    save_state(state)
    return None
