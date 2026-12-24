import csv, io, math, zipfile
from datetime import datetime, timezone
import requests

BASE="https://data.binance.vision/data/futures/um/monthly/klines/BTCUSDT/1h/"
START=(2020,1); END=(2026,11)
FEE_SIDE=0.0004
SLIP_SIDE=0.0002
FLOW_WINDOW=6
BREAKOUT_WINDOW=12
FLOW_THRESHOLD=0.18
ATR_STOP=1.5
REWARD_RISK=2.0
MAX_HOLD=24
S=requests.Session()
S.headers.update({"User-Agent":"BTC-Orderflow-Backtest/1.0"})

def months():
    y,m=START
    while (y,m)<=END:
        yield y,m
        m+=1
        if m==13: y,m=y+1,1

def load():
    rows=[]; missing=[]
    for y,m in months():
        tag=f"{y}-{m:02d}"
        url=BASE+f"BTCUSDT-1h-{tag}.zip"
        try:
            r=S.get(url,timeout=30)
            if r.status_code==404:
                missing.append(tag); continue
            r.raise_for_status()
            with zipfile.ZipFile(io.BytesIO(r.content)) as z:
                with z.open(z.namelist()[0]) as raw:
                    for line in io.TextIOWrapper(raw,encoding="utf-8"):
                        a=next(csv.reader([line]))
                        if a and a[0].isdigit():
                            # Binance kline field 9 is taker-buy base volume.
                            rows.append((int(a[0]),float(a[1]),float(a[2]),float(a[3]),
                                         float(a[4]),float(a[5]),float(a[9])))
            print(f"DATA {tag}: downloaded")
        except Exception as e:
            print(f"DATA_ERROR {tag}: {type(e).__name__}: {e}")
            missing.append(tag)
    by_ts={r[0]:r for r in rows}
    rows=[by_ts[k] for k in sorted(by_ts)]
    if len(rows)<30000: raise RuntimeError(f"Insufficient history: {len(rows)} bars; missing={missing}")
    return rows,missing

def ema(xs,n):
    out=[None]*len(xs); alpha=2/(n+1); prev=None
    for i,x in enumerate(xs):
        prev=x if prev is None else alpha*x+(1-alpha)*prev
        out[i]=prev
    return out

def wilder(xs,n):
    out=[None]*len(xs); prev=None; seed=[]
    for i,x in enumerate(xs):
        if x is None: continue
        if prev is None:
            seed.append(x)
            if len(seed)==n: prev=sum(seed)/n; out[i]=prev
        else:
            prev=(prev*(n-1)+x)/n; out[i]=prev
    return out

def indicators(rows):
    close=[r[4] for r in rows]
    e50=ema(close,50); e200=ema(close,200)
    tr=[]
    for i,r in enumerate(rows):
        tr.append(r[2]-r[3] if i==0 else max(r[2]-r[3],abs(r[2]-rows[i-1][4]),abs(r[3]-rows[i-1][4])))
    return e50,e200,wilder(tr,14)

def fee_adjusted_return(side,entry,exitp):
    ein=entry*(1+side*SLIP_SIDE)
    eout=exitp*(1-side*SLIP_SIDE)
    return side*(eout-ein)/ein-2*FEE_SIDE

def build_flow(rows):
    # Signed taker volume: buys minus sells, normalized by total base volume.
    raw=[]
    for r in rows:
        total=r[5]; buy=r[6]
        raw.append((2*buy-total)/total if total>0 else 0.0)
    out=[None]*len(rows)
    for i in range(FLOW_WINDOW-1,len(rows)):
        window=rows[i-FLOW_WINDOW+1:i+1]
        total=sum(x[5] for x in window)
        buy=sum(x[6] for x in window)
        out[i]=(2*buy-total)/total if total>0 else 0.0
    return out

def backtest(rows, flow, e50, e200, atr):
    trades=[]; pos=None
    warm=max(200,FLOW_WINDOW,BREAKOUT_WINDOW)+1
    for i in range(warm,len(rows)-1):
        ts,o,h,l,c,v,tbuy=rows[i]
        if pos:
            age=i-pos["entry_i"]; side=pos["side"]
            stop=pos["stop"]; target=pos["target"]
            exitp=None; reason=None
            if side==1:
                if o<=stop: exitp=o; reason="stop_gap"
                elif o>=target: exitp=o; reason="target_gap"
                elif l<=stop and h>=target: exitp=stop; reason="stop_and_target_same_bar"
                elif l<=stop: exitp=stop; reason="stop"
                elif h>=target: exitp=target; reason="target"
            else:
                if o>=stop: exitp=o; reason="stop_gap"
                elif o<=target: exitp=o; reason="target_gap"
                elif h>=stop and l<=target: exitp=stop; reason="stop_and_target_same_bar"
                elif h>=stop: exitp=stop; reason="stop"
                elif l<=target: exitp=target; reason="target"
            if exitp is None and age>=MAX_HOLD:
                exitp=c; reason="time"
            if exitp is not None:
                trades.append({"entry_time":pos["time"],"exit_time":ts,
                               "net":fee_adjusted_return(side,pos["entry"],exitp),"reason":reason})
                pos=None
        if pos is None and flow[i] is not None and atr[i] and e50[i] and e200[i]:
            prior_high=max(rows[k][2] for k in range(i-BREAKOUT_WINDOW,i))
            prior_low=min(rows[k][3] for k in range(i-BREAKOUT_WINDOW,i))
            side=0
            if flow[i]>=FLOW_THRESHOLD and c>prior_high and e50[i]>e200[i]:
                side=1
            elif flow[i]<=-FLOW_THRESHOLD and c<prior_low and e50[i]<e200[i]:
                side=-1
            if side:
                entry=rows[i+1][1]; risk=ATR_STOP*atr[i]
                pos={"side":side,"entry":entry,"entry_i":i+1,"time":rows[i+1][0],
                     "stop":entry-side*risk,"target":entry+side*risk*REWARD_RISK}
    if pos:
        side=pos["side"]
        trades.append({"entry_time":pos["time"],"exit_time":rows[-1][0],
                       "net":fee_adjusted_return(side,pos["entry"],rows[-1][4]),"reason":"end"})
    return trades

def dt(ts): return datetime.fromtimestamp(ts/1000,tz=timezone.utc)

def stats(trades):
    if not trades: return {"n":0}
    vals=[t["net"] for t in trades]
    wins=[x for x in vals if x>0]; losses=[x for x in vals if x<0]
    eq=peak=1.0; mdd=0.0
    for x in vals:
        eq*=1+x; peak=max(peak,eq); mdd=min(mdd,eq/peak-1)
    mean=sum(vals)/len(vals)
    sd=math.sqrt(sum((x-mean)**2 for x in vals)/(len(vals)-1)) if len(vals)>1 else 0
    return {"n":len(vals),"win_pct":100*len(wins)/len(vals),
            "net_compound_pct":100*(eq-1),"mean_trade_pct":100*mean,
            "profit_factor":sum(wins)/abs(sum(losses)) if losses else float("inf"),
            "max_drawdown_pct":100*mdd,
            "t_stat":mean/(sd/math.sqrt(len(vals))) if sd else 0}

def flow_diagnostics(rows, flow):
    # Descriptive forward-return study; signals are measured at close, returns start next open.
    for horizon in (1,4,12,24):
        samples=[]
        for i in range(len(rows)-horizon-1):
            if flow[i] is not None and abs(flow[i])>=FLOW_THRESHOLD:
                side=1 if flow[i]>0 else -1
                ret=side*(rows[i+horizon][4]/rows[i+1][1]-1)
                samples.append(ret)
        if samples:
            print(f"FLOW_DIAGNOSTIC horizon={horizon}h n={len(samples)} mean_aligned_pct={100*sum(samples)/len(samples):.5f} positive_pct={100*sum(x>0 for x in samples)/len(samples):.2f}")

def main():
    rows,missing=load()
    flow=build_flow(rows); e50,e200,atr=indicators(rows)
    print(f"DATA_SUMMARY bars={len(rows)} start={dt(rows[0][0])} end={dt(rows[-1][0])} missing={len(missing)}")
    if missing: print("MISSING_MONTHS "+",".join(missing))
    flow_diagnostics(rows,flow)
    trades=backtest(rows,flow,e50,e200,atr)
    print(f"TOTAL_TRADES {len(trades)}")
    for name,lo,hi in [("TRAIN_2020_2023",2020,2023),("VALIDATION_2024",2024,2024),("OUT_OF_SAMPLE_2025_2026",2025,2026)]:
        subset=[t for t in trades if lo<=dt(t["exit_time"]).year<=hi]
        print(name,stats(subset))
    print("EXIT_REASONS",{k:sum(t["reason"]==k for t in trades) for k in sorted(set(t["reason"] for t in trades))})
    print(f"RULES taker_flow_window={FLOW_WINDOW}h threshold=+/-{FLOW_THRESHOLD} breakout={BREAKOUT_WINDOW}h EMA50/EMA200 stop={ATR_STOP}ATR target={ATR_STOP*REWARD_RISK}ATR max_hold={MAX_HOLD}h")
    print("FLOW_SOURCE Binance USD-M futures kline taker_buy_base_volume; not all exchanges; no order-book depth")
    print("COST fee=0.04%_per_side slippage=0.02%_per_side leverage=1x funding=excluded (optimistic)")
    if len(trades)<50: raise RuntimeError("Too few trades for a minimally useful evaluation")
if __name__=="__main__": main()
