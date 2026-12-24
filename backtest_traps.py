import time
from datetime import datetime, timezone
import whale_analyzer as detector

DAYS = 30
LIMIT = 1000
FEE_ROUND_TRIP = 0.001  # conservative placeholder: 0.10% total, adjust to actual KCEX fees
HORIZONS = (1, 3, 6, 12)  # 5, 15, 30, 60 minutes


def fetch_history(days=DAYS):
    end_ms = int(time.time() * 1000)
    start_ms = end_ms - days * 24 * 60 * 60 * 1000
    rows = []
    cursor = start_ms
    while cursor < end_ms:
        batch = detector.get_json(
            f"{detector.BINANCE_BASE}/api/v3/klines",
            {"symbol": detector.SYMBOL, "interval": "5m",
             "startTime": cursor, "endTime": end_ms, "limit": LIMIT}
        )
        if not batch:
            break
        rows.extend(batch)
        cursor = int(batch[-1][0]) + 5 * 60 * 1000
        if len(batch) < LIMIT:
            break
        time.sleep(0.15)

    now_ms = int(time.time() * 1000)
    candles = []
    for row in rows:
        # Exclude any candle that had not closed at retrieval time.
        if int(row[6]) >= now_ms:
            continue
        candles.append({
            "time": int(row[0]), "open": float(row[1]),
            "high": float(row[2]), "low": float(row[3]),
            "close": float(row[4]), "volume": float(row[5]),
            "taker_buy": float(row[9]),
        })
    # Deduplicate and sort.
    unique = {c["time"]: c for c in candles}
    return [unique[k] for k in sorted(unique)]


def simulate(candles):
    state = detector.default_state()
    entries = []
    last_candle_time = 0

    # Start with 60 bars so every rolling window has adequate history.
    for i in range(60, len(candles)):
        window = candles[max(0, i - 159):i + 1]
        analysis = detector.analyze_traps(window)
        signal, changed = detector.confirm_signal(state, analysis["candidate"],
                                                   analysis["candle_time"])
        if analysis["candle_time"] == last_candle_time:
            continue
        last_candle_time = analysis["candle_time"]
        if signal in ("LONG", "SHORT") and changed:
            entries.append({
                "index": i, "time": candles[i]["time"],
                "signal": signal, "entry": candles[i]["close"],
            })
    return entries


def main():
    print(f"BTC TRAP DETECTOR BACKTEST | {DAYS} days | 5m")
    candles = fetch_history()
    if len(candles) < 500:
        raise RuntimeError(f"Not enough historical candles: {len(candles)}")
    entries = simulate(candles)
    print(f"Data: {len(candles)} closed candles")
    print(f"From: {datetime.fromtimestamp(candles[0]['time']/1000, timezone.utc)}")
    print(f"To:   {datetime.fromtimestamp(candles[-1]['time']/1000, timezone.utc)}")
    print(f"Signals: {len(entries)} (only confirmed changes to LONG/SHORT)")
    print(f"Assumed round-trip fee: {FEE_ROUND_TRIP*100:.2f}%")
    print("")

    for horizon in HORIZONS:
        completed = []
        for trade in entries:
            exit_i = trade["index"] + horizon
            if exit_i >= len(candles):
                continue
            exit_price = candles[exit_i]["close"]
            gross = (exit_price / trade["entry"] - 1.0)
            if trade["signal"] == "SHORT":
                gross = -gross
            net = gross - FEE_ROUND_TRIP
            completed.append(net)

        if not completed:
            print(f"{horizon*5:>2}m: no completed signals")
            continue
        wins = sum(1 for x in completed if x > 0)
        avg = sum(completed) / len(completed)
        total = sum(completed)
        print(
            f"{horizon*5:>2}m: n={len(completed):4d} | "
            f"win={wins/len(completed)*100:5.1f}% | "
            f"avg_net={avg*100:+.3f}% | "
            f"sum_net={total*100:+.2f}%"
        )

    print("")
    print("IMPORTANT: close-to-close paper test only; no order-book or real fills.")
    print("No slippage model. Fee is an explicit placeholder, not a KCEX fee quote.")
    print("This test does not prove future profitability.")


if __name__ == "__main__":
    main()
