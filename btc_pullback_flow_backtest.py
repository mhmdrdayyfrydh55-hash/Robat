"""Pre-registered BTCUSDT 1h pullback + taker-flow backtest.
Uses Binance USD-M monthly klines. No parameter optimization.
4h trend uses only completed 4h candles; entry is next 1h open.
"""
import csv, io, math, zipfile
from datetime import datetime, timezone
import requests

BASE="https://data.binance.vision/data/futures/um/monthly/klines/BTCUSDT/1h/"
START=(2020,1); END=(2026,11)
FEE_SIDE=0.0004
SLIP_SIDE=0.0002
FLOW_WINDOW=3
FLOW_MIN=0.05
ATR_STOP=1.2
RR=2.0
MAX_HOLD=12
S=requests.Session()
S.headers.update({"User-Agent":"BTC-Pullback-Flow-Backtest/1.0"})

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
        try:
            r=S.get(BASE+f"BTCUSDT-1h-{tag}.zip",timeout=30)
            if r.status_code==404: missing.append(tag); continue
            r.raise_for_status()
            with zipfile.ZipFile(io.BytesIO(r.content)) as z:
                with z.open(z.namelist()[0]) as raw:
                    for line in io.TextIOWrapper(raw,encoding="utf-8"):
                        a=next(csv.reader([line]))
                        if a and a[0].isdigit():
                            rows.append((int(a[0]),float(a[1]),float(a[2]),float(a[3]),float(a[4]),float(a[5]),float(a[9])))
            print("DOWNLOADED",tag)
        except Exception as e:
            missing.append(tag); print("DOWNLOAD_ERROR",tag,type(e).__name__,str(e))
    by_ts={x[0]:x for x in rows}
    rows=[by_ts[k] for k in sorted(by_ts)]
    if len(rows)<30000: raise RuntimeError(f"Insufficient data: {len(rows)} bars; missing={missing}")
    return rows,missing

def ema(values,n):
    out=[None]*len(values); a=2/(n+1); p=None
    for i,x in enumerate(values):
        p=x if p is None else a*x+(1-a)*p
        out[i]=p
    return out

def wilder(values,n):
    out=[None]*len(values); seed=[]; p=None
    for i,x in enumerate(values):
        if p is None:
            seed.append(x)
            if len(seed)==n: p=sum(seed)/n; out[i]=p
        else:
            p=(p*(n-1)+x)/n; out[i]=p
    return out

def indicators(rows):
    c=[r[4] for r in rows]
    tr=[r[2]-r[3] if i==0 else max(r[2]-r[3],abs(r[2]-c[i-1]),abs(r[3]-c[i-1])) for i,r in enumerate(rows)]
    e20=ema(c,20); e50=ema(c,50); atr=wilder(tr,14)
    # Build completed 4h closes. A 4h value becomes available only at its final hourly close.
    buckets={}
    for i,r in enumerate(rows):
        b=r[0]//14400000
        buckets.setdefault(b,[]).append((i,r[4]))
    bkeys=sorted(buckets)
    hclose=[buckets[b][-1][1] for b in bkeys]
    h20=ema(hclose,20); h50=ema(hclose,50)
    trend=[None]*len(rows); k=0; last=None
    for i,r in enumerate(rows):
        b=r[0]//14400000
        # The current 4h candle is incomplete until its last hourly candle closes.
        if (r[0]//3600000)%4==3:
            while k<len(bkeys) and bkeys[k]<=b:
                if h20[k] is not None and h50[k] is not None:
                    last=1 if h20[k]>h50[k] else (-1 if h20[k]<h50[k] else 0)
                k+=1
        trend[i]=last
    flow=[None]*len(rows)
    for i in range(FLOW_WINDOW-1,len(rows)):
        w=rows[i-FLOW_WINDOW+1:i+1]
        vol=sum(x[5] for x in w); buy=sum(x[6] for x in w)
        flow[i]=(2*buy-vol)/vol if vol else 0
    return e20,e50,atr,trend,flow

def net_return(side,entry,exitp):
    actual_in=entry*(1+side*SLIP_SIDE)
    actual_out=exitp*(1-side*SLIP_SIDE)
    return side*(actual_out-actual_in)/actual_in-2*FEE_SIDE

def run(rows,ind):
    e20,e50,atr,trend,flow=ind
    trades=[]; pos=None
    for i in range(60,len(rows)-1):
        ts,o,h,l,c,v,tbuy=rows[i]
        if pos:
            age=i-pos["i"]; s=pos["side"]; stop=pos["stop"]; target=pos["target"]
            xp=reason=None
            if s==1:
                if o<=stop: xp=o; reason="stop_gap"
                elif o>=target: xp=o; reason="target_gap"
                elif l<=stop: xp=stop; reason="stop"
                elif h>=target: xp=target; reason="target"
            else:
                if o>=stop: xp=o; reason="stop_gap"
                elif o<=target: xp=o; reason="target_gap"
                elif h>=stop: xp=stop; reason="stop"
                elif l<=target: xp=target; reason="target"
            if xp is None and age>=MAX_HOLD: xp=c; reason="time"
            if xp is not None:
                trades.append({"entry_time":pos["time"],"exit_time":ts,"net":net_return(s,pos["entry"],xp),"reason":reason})
                pos=None
        if pos is None and atr[i] and e20[i] and trend[i] and flow[i] is not None:
            # Pullback touched the fast EMA during one of the last 3 closed bars, then reclaimed it.
            touched_long=any(rows[j][3]<=e20[j]+0.15*atr[j] for j in range(i-2,i+1))
            touched_short=any(rows[j][2]>=e20[j]-0.15*atr[j] for j in range(i-2,i+1))
            side=0
            if trend[i]==1 and e20[i]>e50[i] and touched_long and c>e20[i] and flow[i]>=FLOW_MIN:
                side=1
            elif trend[i]==-1 and e20[i]<e50[i] and touched_short and c<e20[i] and flow[i]<=-FLOW_MIN:
                side=-1
            if side:
                entry=rows[i+1][1]; risk=ATR_STOP*atr[i]
                pos={"side":side,"entry":entry,"i":i+1,"time":rows[i+1][0],
                     "stop":entry-side*risk,"target":entry+side*risk*RR}
    if pos:
        trades.append({"entry_time":pos["time"],"exit_time":rows[-1][0],"net":net_return(pos["side"],pos["entry"],rows[-1][4]),"reason":"end"})
    return trades

def stamp(ts): return datetime.fromtimestamp(ts/1000,tz=timezone.utc)
def stats(ts):
    if not ts: return {"n":0}
    x=[t["net"] for t in ts]; wins=[v for v in x if v>0]; losses=[v for v in x if v<0]
    eq=peak=1.; dd=0.
    for v in x:
        eq*=1+v; peak=max(peak,eq); dd=min(dd,eq/peak-1)
    mean=sum(x)/len(x); sd=math.sqrt(sum((v-mean)**2 for v in x)/(len(x)-1)) if len(x)>1 else 0
    return {"n":len(x),"win_pct":round(100*len(wins)/len(x),2),"net_compound_pct":round(100*(eq-1),2),
            "mean_trade_pct":round(100*mean,5),"profit_factor":round(sum(wins)/abs(sum(losses)),4) if losses else None,
            "max_drawdown_pct":round(100*dd,2),"t_stat":round(mean/(sd/math.sqrt(len(x))),4) if sd else 0}

def main():
    rows,missing=load(); ind=indicators(rows); trades=run(rows,ind)
    print("DATA_SUMMARY",{"bars":len(rows),"start":stamp(rows[0][0]).isoformat(),"end":stamp(rows[-1][0]).isoformat(),"missing_months":missing})
    print("TOTAL_TRADES",len(trades))
    for name,lo,hi in [("TRAIN_2020_2023",2020,2023),("VALIDATION_2024",2024,2024),("OOS_2025_2026",2025,2026)]:
        part=[t for t in trades if lo<=stamp(t["exit_time"]).year<=hi]
        print(name,stats(part))
    print("EXIT_REASONS",{k:sum(t["reason"]==k for t in trades) for k in sorted({t["reason"] for t in trades})})
    print("FIXED_RULES",{"flow_window_h":FLOW_WINDOW,"flow_threshold":FLOW_MIN,"trend":"completed 4h EMA20/EMA50 plus 1h EMA20/EMA50","pullback":"EMA20 touch within last 3 bars and close reclaim","stop_ATR":ATR_STOP,"target_R":RR,"max_hold_h":MAX_HOLD})
    print("COSTS","0.04% fee per side + 0.02% slippage per side; 1x; funding excluded (optimistic)")
    print("LIMITS","Kline taker-buy volume proxy; Binance USD-M only; no order-book depth; 1h resolution")
    if len(trades)<50: raise RuntimeError(f"Insufficient sample: {len(trades)} trades (<50); do not infer profitability")
if __name__=="__main__": main()
