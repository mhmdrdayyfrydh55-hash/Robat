import csv, io, math, zipfile, time
from datetime import datetime, timezone
import requests

BASE="https://data.binance.vision/data/futures/um/monthly/klines/BTCUSDT/1h/"
START=(2020,1); END=(2026,11)
FEE_PER_SIDE=0.0004
SLIPPAGE_PER_SIDE=0.0002
MAX_HOLD=12
S=requests.Session(); S.headers.update({"User-Agent":"BTC-Edge-Backtest/1.0"})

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
        name=f"BTCUSDT-1h-{tag}.zip"
        url=BASE+name
        try:
            r=S.get(url,timeout=30)
            if r.status_code==404:
                missing.append(tag); continue
            r.raise_for_status()
            with zipfile.ZipFile(io.BytesIO(r.content)) as z:
                fn=z.namelist()[0]
                for line in io.TextIOWrapper(z.open(fn),encoding="utf-8"):
                    a=next(csv.reader([line]))
                    if not a or not a[0].isdigit(): continue
                    rows.append((int(a[0]),float(a[1]),float(a[2]),float(a[3]),float(a[4]),float(a[5])))
            print(f"DATA {tag}: downloaded")
        except Exception as e:
            print(f"DATA_ERROR {tag}: {type(e).__name__}: {e}")
            missing.append(tag)
    rows.sort(key=lambda x:x[0])
    dedup={r[0]:r for r in rows}
    rows=[dedup[k] for k in sorted(dedup)]
    if len(rows)<30000: raise RuntimeError(f"Insufficient history: {len(rows)} bars; missing months={missing}")
    return rows,missing

def ema(values,period):
    out=[None]*len(values); alpha=2/(period+1); prev=None
    for i,x in enumerate(values):
        prev=x if prev is None else alpha*x+(1-alpha)*prev
        out[i]=prev
    return out

def rsi(values,period=14):
    out=[None]*len(values)
    gains=[]; losses=[]
    ag=al=None
    for i in range(1,len(values)):
        d=values[i]-values[i-1]; g=max(d,0); l=max(-d,0)
        if i<=period:
            gains.append(g); losses.append(l)
            if i==period: ag=sum(gains)/period; al=sum(losses)/period
        else:
            ag=(ag*(period-1)+g)/period; al=(al*(period-1)+l)/period
        if i>=period:
            out[i]=100 if al==0 else 100-100/(1+ag/al)
    return out

def dt(ts):
    return datetime.fromtimestamp(ts/1000,tz=timezone.utc)

def backtest(rows):
    close=[r[4] for r in rows]
    e20,e50,e200=ema(close,20),ema(close,50),ema(close,200)
    rv=rsi(close)
    trades=[]; pos=None
    for i in range(200,len(rows)-1):
        ts,o,h,l,c,v=rows[i]
        if pos:
            age=i-pos["entry_i"]
            exit_signal=(c<e20[i]) if pos["side"]==1 else (c>e20[i])
            if exit_signal or age>=MAX_HOLD:
                xopen=rows[i+1][1]
                side=pos["side"]
                entry=pos["entry"]*(1+side*SLIPPAGE_PER_SIDE)
                exitp=xopen*(1-side*SLIPPAGE_PER_SIDE)
                gross=side*(exitp-entry)/entry
                net=gross-2*FEE_PER_SIDE
                trades.append({"entry_time":pos["time"],"exit_time":rows[i+1][0],"side":side,"bars":age+1,"net":net})
                pos=None
        if pos is None:
            long=(e20[i]>e50[i]>e200[i] and c>e20[i] and rv[i] is not None and rv[i]>55)
            short=(e20[i]<e50[i]<e200[i] and c<e20[i] and rv[i] is not None and rv[i]<45)
            if long or short:
                side=1 if long else -1
                pos={"side":side,"entry":rows[i+1][1],"entry_i":i+1,"time":rows[i+1][0]}
    if pos:
        side=pos["side"]; xopen=rows[-1][4]
        entry=pos["entry"]*(1+side*SLIPPAGE_PER_SIDE); exitp=xopen*(1-side*SLIPPAGE_PER_SIDE)
        net=side*(exitp-entry)/entry-2*FEE_PER_SIDE
        trades.append({"entry_time":pos["time"],"exit_time":rows[-1][0],"side":side,"bars":len(rows)-1-pos["entry_i"],"net":net})
    return trades

def metrics(trades,label):
    t=[x for x in trades if label(x)]
    if not t: return {"n":0}
    vals=[x["net"] for x in t]; wins=[x for x in vals if x>0]; losses=[x for x in vals if x<0]
    eq=peak=1.0; mdd=0
    for x in vals:
        eq*=1+x; peak=max(peak,eq); mdd=min(mdd,eq/peak-1)
    mean=sum(vals)/len(vals)
    sd=math.sqrt(sum((x-mean)**2 for x in vals)/(len(vals)-1)) if len(vals)>1 else 0
    pf=sum(wins)/abs(sum(losses)) if losses else float("inf")
    return {"n":len(t),"win_pct":100*len(wins)/len(t),"net_compound_pct":100*(eq-1),"mean_trade_pct":100*mean,"profit_factor":pf,"max_drawdown_pct":100*mdd,"t_stat":mean/(sd/math.sqrt(len(vals))) if sd else 0}

def main():
    rows,missing=load()
    print(f"DATA_SUMMARY bars={len(rows)} from={dt(rows[0][0])} to={dt(rows[-1][0])} missing_months={len(missing)}")
    if missing: print("MISSING_MONTHS "+",".join(missing))
    trades=backtest(rows)
    print(f"TOTAL_TRADES {len(trades)}")
    periods=[
      ("TRAIN_2020_2023",lambda x:dt(x["exit_time"]).year<=2023),
      ("VALIDATION_2024",lambda x:dt(x["exit_time"]).year==2024),
      ("OUT_OF_SAMPLE_2025_2026",lambda x:dt(x["exit_time"]).year>=2025),
    ]
    for name,fn in periods:
        print(name,metrics(trades,fn))
    print("COST_MODEL fee_per_side=0.04% slippage_per_side=0.02% leverage=1x funding_cost=NOT_INCLUDED (results optimistic)")
    if len(trades)<100: raise RuntimeError("Too few trades for a meaningful evaluation")
if __name__=="__main__": main()
