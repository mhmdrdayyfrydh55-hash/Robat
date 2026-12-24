import csv, io, zipfile, requests
from datetime import datetime, timezone

# Fixed sample: one complete UTC day (15th) from each month, Jan-Nov 2025 and 2026.
# Daily archives keep the experiment bounded while retaining real executed aggTrades.
BASE = "https://data.binance.vision/data/futures/um/daily/aggTrades/BTCUSDT/"
DATES = [(y, m, 15) for y in (2025, 2026) for m in range(1, 12)]
COST_ROUND_TRIP_PCT = 0.12
SESSION = requests.Session()
SESSION.headers.update({"User-Agent": "BTC-AggTrade-OrderFlow-Test/2.0"})

def load_day(y, m, d):
    tag = f"{y}-{m:02d}-{d:02d}"
    name = f"BTCUSDT-aggTrades-{tag}.zip"
    r = SESSION.get(BASE + name, timeout=(20, 120))
    if r.status_code == 404:
        raise RuntimeError(f"Missing daily archive: {name}")
    r.raise_for_status()
    buckets = {}
    with zipfile.ZipFile(io.BytesIO(r.content)) as z:
        with z.open(z.namelist()[0]) as raw:
            for row in csv.reader(io.TextIOWrapper(raw, encoding="utf-8")):
                if not row or not row[0].isdigit():
                    continue
                ts, px, qty = int(row[5]), float(row[1]), float(row[2])
                buyer_maker = row[6].strip().lower() == "true"
                bucket = ts // 300000 * 300000
                signed = -qty if buyer_maker else qty
                x = buckets.get(bucket)
                if x is None:
                    buckets[bucket] = [px, px, qty, signed, 1]
                else:
                    x[1] = px
                    x[2] += qty
                    x[3] += signed
                    x[4] += 1
    print(f"DAY_OK {tag} bars={len(buckets)} bytes={len(r.content)}", flush=True)
    return buckets

def main():
    allbars = {}
    for y, m, d in DATES:
        allbars.update(load_day(y, m, d))
    keys = sorted(allbars)
    bars = [(k, *allbars[k][:2], allbars[k][2], allbars[k][3] / allbars[k][2], allbars[k][4])
            for k in keys if allbars[k][2] > 0]
    print(f"DATA_SUMMARY days={len(DATES)} bars={len(bars)} first={datetime.fromtimestamp(bars[0][0]/1000, tz=timezone.utc)} last={datetime.fromtimestamp(bars[-1][0]/1000, tz=timezone.utc)}", flush=True)

    for horizon in (1, 3, 12):
        rows = []
        for i in range(len(bars) - horizon):
            t, op, close, vol, imbalance, count = bars[i]
            # Require all intervening 5m bars to be contiguous; no overnight/month gaps.
            if any(bars[i+j][0] != t + j*300000 for j in range(1, horizon+1)):
                continue
            entry = bars[i+1][1]
            exit_price = bars[i+horizon][2]
            if entry > 0:
                rows.append((imbalance, (exit_price / entry - 1) * 100))
        if not rows:
            print(f"HORIZON bars={horizon} n=0")
            continue
        rows.sort(key=lambda x: x[0])
        chunks = [rows[j*len(rows)//10:(j+1)*len(rows)//10] for j in range(10)]
        deciles = []
        for j, g in enumerate(chunks):
            if g:
                deciles.append((j+1, len(g), round(sum(x[1] for x in g)/len(g), 5),
                                round(100*sum(x[1] > 0 for x in g)/len(g), 2)))
        print(f"FLOW_DECILES horizon_bars={horizon} (decile,n,mean_raw_pct,positive_pct)={deciles}", flush=True)

        for label, subset in (("BUY", [x for x in rows if x[0] >= 0.20]),
                              ("SELL", [x for x in rows if x[0] <= -0.20])):
            if not subset:
                print(f"THRESHOLD {label} horizon_bars={horizon} n=0", flush=True)
                continue
            mean_raw = sum(x[1] for x in subset) / len(subset)
            directed = mean_raw if label == "BUY" else -mean_raw
            wins = sum((x[1] > 0) if label == "BUY" else (x[1] < 0) for x in subset)
            win_pct = 100 * wins / len(subset)
            print(f"THRESHOLD {label} horizon_bars={horizon} n={len(subset)} mean_directional_pct={directed:.5f} win_pct={win_pct:.2f} net_after_roundtrip_cost_pct={directed-COST_ROUND_TRIP_PCT:.5f}", flush=True)

    print("LIMITATIONS: one sampled UTC day per month; Binance USD-M only; aggTrades are executed aggregated trades, not order-book cancellations or all exchanges; funding excluded; overlapping forward observations are descriptive, not independent trades.", flush=True)

if __name__ == "__main__":
    main()
