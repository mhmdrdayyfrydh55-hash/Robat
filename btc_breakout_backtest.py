import csv, io, math, zipfile
from datetime import datetime, timezone
import requests

BASE="https://data.binance.vision/data/futures/um/monthly/klines/BTCUSDT/1h/"
START=(2020,1); END=(2026,11)
FEE_SIDE=0.0004
SLIP_SIDE=0.0002
LOOKBACK=24
ATR_STOP=2.0
REWARD_RISK=2.0
MAX_HOLD=36
S=requests.Session()
S.headers.update({"User-Agent":"BTC-Breakout-Momentum-Backtest/1.0"})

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
                            rows.append((int(a[0]),float(a[1]),float(a[2]),float(a[3]),float(a[4]),float(a[5])))
            print(f"DATA {tag}: downloaded")
        except Exception as e:
            print(f"DATA_ERROR {tag}: {type(e).__name__}: {e}")
            missing.append(tag)
    by_ts={r[0]:r for r in rows}
    rows=[by_ts[k] for k in sorted(by_ts)]
    if len(rows)<30000: raise RuntimeError(f"Insufficient history: {len(rows)} bars; missing={missing}")
    return rows,missing

def ema(xs,n):
    out=[None]*len(xs); a=2/(n+1); p=None
    for i,x in enumerate(xs):
        p=x if p is None else a*x+(1-a)*p
        out[i]=p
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
    c=[r[4] for r in rows]
    e50=ema(c,50); e200=ema(c,200)
    tr=[]; plus=[]; minus=[]
    for i,r in enumerate(rows):
        if i==0:
            tr.append(r[2]-r[3]); plus.append(0); minus.append(0); continue
        prev=rows[i-1][4]
        tr.append(max(r[2]-r[3],abs(r[2]-prev),abs(r[3]-prev)))
        up=r[2]-rows[i-1][2]; dn=rows[i-1][3]-r[3]
        plus.append(up if up>dn and up>0 else 0)
        minus.append(dn if dn>up and dn>0 else 0)
    atr=wilder(tr,14)
    smtr=wilder(tr,14); sp=wilder(plus,14); sm=wilder(minus,14)
    dx=[None]*len(rows)
    for i in range(len(rows)):
        if smtr[i] and smtr[i]>0:
            pdi=100*sp[i]/smtr[i]; mdi=100*sm[i]/smtr[i]
            den=pdi+mdi
            if den: dx[i]=100*abs(pdi-mdi)/den
    adx=wilder(dx,14)
    return e50,e200,atr,adx

def fee_adjusted_return(side,entry,exitp):
    ein=entry*(1+side*SLIP_SIDE)
    eout=exitp*(1-side*SLIP_SIDE)
    return side*(eout-ein)/ein-2*FEE_SIDE

def backtest(rows):
    e50,e200,atr,adx=indicators(rows)
    trades=[]; pos=None
    for i in range(LOOKBACK+200,len(rows)-1):
        ts,o,h,l,c,v=rows[i]
        if pos:
            age=i-pos["entry_i"]
            side=pos["side"]; stop=pos["stop"]; target=pos["target"]
            exitp=None; reason=None
            # Conservative OHLC handling: if stop and target both touch, assume stop first.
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
                trades.append({"entry_time":pos["time"],"exit_time":ts,"side":side,
                               "net":fee_adjusted_return(side,pos["entry"],exitp),"reason":reason})
                pos=None
        if pos is None and i>=LOOKBACK and atr[i] and adx[i] is not None and adx[i]>20:
            prior_high=max(rows[k][2] for k in range(i-LOOKBACK,i))
            prior_low=min(rows[k][3] for k in range(i-LOOKBACK,i))
            side=1 if c>prior_high and e50[i]>e200[i] else (-1 if c<prior_low and e50[i]<e200[i] else 0)
            if side:
                entry=rows[i+1][1]
                risk=ATR_STOP*atr[i]
                pos={"side":side,"entry":entry,"entry_i":i+1,"time":rows[i+1][0],
                     "stop":entry-side*risk,"target":entry+side*risk*REWARD_RISK}
    if pos:
        side=pos["side"]; exitp=rows[-1][4]
        trades.append({"entry_time":pos["time"],"exit_time":rows[-1][0],"side":side,
                       "net":fee_adjusted_return(side,pos["entry"],exitp),"reason":"end"})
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

def buy_hold(rows, start, end):
    selected=[r for r in rows if start<=dt(r[0]).year<=end]
    if len(selected)<2: return None
    return 100*(selected[-1][4]/selected[0][1]-1)

def main():
    rows,missing=load()
    print(f"DATA_SUMMARY bars={len(rows)} start={dt(rows[0][0])} end={dt(rows[-1][0])} missing={len(missing)}")
    if missing: print("MISSING_MONTHS "+",".join(missing))
    trades=backtest(rows)
    print(f"TOTAL_TRADES {len(trades)}")
    for name,lo,hi in [("TRAIN_2020_2023",2020,2023),("VALIDATION_2024",2024,2024),("OUT_OF_SAMPLE_2025_2026",2025,2026)]:
        subset=[t for t in trades if lo<=dt(t["exit_time"]).year<=hi]
        print(name,stats(subset))
        print(name+"_BUY_HOLD_PCT",buy_hold(rows,lo,hi))
    print("EXIT_REASONS",{k:sum(t["reason"]==k for t in trades) for k in sorted(set(t["reason"] for t in trades))})
    print("RULES breakout=24h_high_low trend=EMA50/EMA200 ADX14>20 stop=2ATR target=4ATR max_hold=36h")
    print("COST fee=0.04%_per_side slippage=0.02%_per_side leverage=1x funding=excluded (optimistic)")
    if len(trades)<100: raise RuntimeError("Too few trades")
if __name__=="__main__": main()
