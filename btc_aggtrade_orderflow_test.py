import csv, io, zipfile, requests, math
from collections import defaultdict
from datetime import datetime, timezone

# Real Binance USD-M aggregate trades. Sampled, fixed months; no parameter tuning.
BASE = "https://data.binance.vision/data/futures/um/monthly/aggTrades/BTCUSDT/"
MONTHS = [(2025,m) for m in (1,3,5,7,9,11)] + [(2026,m) for m in (1,3,5,7,9,11)]
FEE_PER_SIDE = 0.0004
SLIP_PER_SIDE = 0.0002
SESSION = requests.Session()
SESSION.headers.update({"User-Agent":"BTC-AggTrade-OrderFlow-Test/1.0"})

def load_month(y,m):
    tag=f"{y}-{m:02d}"
    name=f"BTCUSDT-aggTrades-{tag}.zip"
    url=BASE+name
    r=SESSION.get(url,timeout=120)
    if r.status_code==404:
        raise RuntimeError(f"Missing archive {name}")
    r.raise_for_status()
    buckets={}
    with zipfile.ZipFile(io.BytesIO(r.content)) as z:
        with z.open(z.namelist()[0]) as raw:
            for row in csv.reader(io.TextIOWrapper(raw,encoding="utf-8")):
                if not row or not row[0].isdigit(): continue
                # aggTrade columns: id, price, qty, firstId, lastId, time, isBuyerMaker
                ts=int(row[5]); px=float(row[1]); qty=float(row[2])
                buyer_maker=row[6].strip().lower()=="true"
                bucket=ts//300000*300000
                x=buckets.get(bucket)
                if x is None:
                    # open, close, total qty, signed qty, trade count
                    buckets[bucket]=[px,px,qty,(-qty if buyer_maker else qty),1]
                else:
                    x[1]=px; x[2]+=qty; x[3]+=(-qty if buyer_maker else qty); x[4]+=1
    print(f"MONTH_OK {tag} bars={len(buckets)} archive_bytes={len(r.content)}",flush=True)
    return buckets

def main():
    allbars={}
    for y,m in MONTHS:
        allbars.update(load_month(y,m))
    keys=sorted(allbars)
    bars=[]
    for k in keys:
        op,cl,vol,sv,n=allbars[k]
        if vol>0:
            bars.append((k,op,cl,vol,sv/vol,n))
    print(f"DATA_SUMMARY sampled_months={len(MONTHS)} five_minute_bars={len(bars)} first={datetime.fromtimestamp(bars[0][0]/1000,tz=timezone.utc)} last={datetime.fromtimestamp(bars[-1][0]/1000,tz=timezone.utc)}",flush=True)
    # Forward returns: next bar open to close after 1, 3 and 12 bars.
    # Test raw signed-flow deciles and fixed +/-20% thresholds, not tuned.
    for horizon in (1,3,12):
        rows=[]
        for i in range(len(bars)-horizon-1):
            t,o,c,v,imb,n=bars[i]
            # Do not let sampled-month boundaries or missing 5m buckets create fake forward returns.
            if bars[i+1][0] != t+300000 or bars[i+horizon][0] != t+horizon*300000:
                continue
            nxt=bars[i+1][1]
            end=bars[i+horizon][2]
            if nxt>0:
                rows.append((imb,(end/nxt-1)*100))
        rows.sort(key=lambda x:x[0])
        if not rows: continue
        chunks=[rows[j*len(rows)//10:(j+1)*len(rows)//10] for j in range(10)]
        dec=[]
        for j,g in enumerate(chunks):
            if g:
                dec.append((j+1,len(g),round(sum(x[1] for x in g)/len(g),5),round(100*sum(x[1]>0 for x in g)/len(g),2)))
        print(f"FLOW_DECILES horizon_bars={horizon} decile_n_mean_return_pct_win_pct={dec}",flush=True)
        for label,subset in (("BUY", [x for x in rows if x[0]>=0.20]),("SELL",[x for x in rows if x[0]<=-0.20])):
            if not subset: print(f"THRESHOLD {label} n=0"); continue
            # Directional continuation, with fixed exit at horizon close.
            gross=sum(x[1] for x in subset)/len(subset)
            # Directional win rate: positive returns for buys, negative for sells.
            win=(sum(x[1]>0 for x in subset) if label=="BUY" else sum(x[1]<0 for x in subset))/len(subset)*100
            # Cost of round trip 0.12% (two 0.04% fees + two 0.02% slippage).
            directed=gross if label=="BUY" else -gross
            print(f"THRESHOLD {label} horizon_bars={horizon} n={len(subset)} mean_signed_return_pct={directed:.5f} win_pct={win:.2f} net_after_cost_pct={directed-0.12:.5f}",flush=True)
    print("LIMITATIONS sampled months only; aggTrades are Binance USD-M aggregated executions, not full order book; fixed 5m buckets; 1x spot-like directional return; funding excluded.",flush=True)

if __name__=="__main__": main()
