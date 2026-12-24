import csv, io, math, zipfile
from datetime import datetime, timezone
import requests

# Fixed, pre-registered BTCUSDT USD-M futures 5m experiment.
# 2022-01 through 2026-11; no parameter search.
BASE = "https://data.binance.vision/data/futures/um/monthly/klines/BTCUSDT/5m/"
START, END = (2022, 1), (2026, 11)
FEE, SLIP = 0.0004, 0.0002
S = requests.Session()
S.headers.update({"User-Agent": "BTC-Market-Structure-Test/1.0"})

def months():
    y, m = START
    while (y, m) <= END:
        yield y, m
        m += 1
        if m == 13: y, m = y + 1, 1

def load():
    rows, missing = [], []
    for y, m in months():
        tag = f"{y}-{m:02d}"
        name = f"BTCUSDT-5m-{tag}.zip"
        try:
            r = S.get(BASE + name, timeout=45)
            if r.status_code == 404:
                missing.append(tag); continue
            r.raise_for_status()
            with zipfile.ZipFile(io.BytesIO(r.content)) as z:
                with z.open(z.namelist()[0]) as f:
                    for line in io.TextIOWrapper(f, encoding="utf-8"):
                        a = next(csv.reader([line]))
                        if a and a[0].isdigit():
                            rows.append((int(a[0]), float(a[1]), float(a[2]), float(a[3]), float(a[4]), float(a[5])))
        except Exception as e:
            print(f"DOWNLOAD_ERROR {tag} {type(e).__name__}: {e}")
            missing.append(tag)
        print(f"DOWNLOADED {tag}")
    rows.sort(key=lambda x: x[0])
    d = {x[0]: x for x in rows}
    return [d[k] for k in sorted(d)], missing

def ema(a, n):
    out=[None]*len(a); k=2/(n+1); p=None
    for i,x in enumerate(a):
        p=x if p is None else k*x+(1-k)*p
        out[i]=p
    return out

def rsi(a, n=14):
    out=[None]*len(a); ag=al=None
    for i in range(1,len(a)):
        d=a[i]-a[i-1]; g=max(d,0); l=max(-d,0)
        if i<=n:
            if i==n: ag=sum(max(a[j]-a[j-1],0) for j in range(1,n+1))/n; al=sum(max(a[j-1]-a[j],0) for j in range(1,n+1))/n
        else:
            ag=(ag*(n-1)+g)/n; al=(al*(n-1)+l)/n
        if i>=n: out[i]=100 if al==0 else 100-100/(1+ag/al)
    return out

def indicators(rows):
    c=[x[4] for x in rows]; h=[x[2] for x in rows]; l=[x[3] for x in rows]; v=[x[5] for x in rows]
    e20,e50,e200=ema(c,20),ema(c,50),ema(c,200); rv=rsi(c)
    atr=[None]*len(c); tr=[]
    for i in range(len(c)):
        x=h[i]-l[i] if i==0 else max(h[i]-l[i],abs(h[i]-c[i-1]),abs(l[i]-c[i-1]))
        tr.append(x)
        if i>=14: atr[i]=sum(tr[i-13:i+1])/14
    mean=[None]*len(c); sd=[None]*len(c); vratio=[None]*len(c)
    for i in range(48,len(c)):
        w=c[i-48:i]; m=sum(w)/48
        mean[i]=m; sd[i]=math.sqrt(sum((x-m)**2 for x in w)/48)
        vw=v[i-48:i]; vm=sum(vw)/48
        vratio[i]=v[i]/vm if vm else None
    hi=[None]*len(c); lo=[None]*len(c)
    for i in range(48,len(c)):
        hi[i]=max(h[i-48:i]); lo[i]=min(l[i-48:i])
    return c,h,l,e20,e50,e200,rv,atr,mean,sd,vratio,hi,lo

def signal(kind, i, z):
    c,h,l,e20,e50,e200,r,a,m,sd,vr,hi,lo=z
    if i<220 or a[i] is None or r[i] is None: return 0
    if kind=="trend":
        if e20[i]>e50[i]>e200[i] and c[i]>e20[i] and r[i]>55: return 1
        if e20[i]<e50[i]<e200[i] and c[i]<e20[i] and r[i]<45: return -1
    elif kind=="reversion":
        zz=(c[i]-m[i])/sd[i] if sd[i] else 0
        if zz < -2 and r[i]<35: return 1
        if zz > 2 and r[i]>65: return -1
    elif kind=="breakout":
        if vr[i] and vr[i]>1.2 and c[i]>hi[i] and e50[i]>e200[i]: return 1
        if vr[i] and vr[i]>1.2 and c[i]<lo[i] and e50[i]<e200[i]: return -1
    elif kind=="pullback":
        if e50[i]>e200[i] and c[i]>e50[i] and l[i]<=e20[i] and c[i]>e20[i] and r[i]>50: return 1
        if e50[i]<e200[i] and c[i]<e50[i] and h[i]>=e20[i] and c[i]<e20[i] and r[i]<50: return -1
    return 0

def run(kind, rows, z):
    trades=[]; pos=None
    c,h,l,e20,e50,e200,r,a,m,sd,vr,hi,lo=z
    for i in range(220,len(rows)-1):
        ts,o,hh,ll,cc,v=rows[i]
        closed_this_bar=False
        if pos:
            side=pos["side"]; age=i-pos["i"]
            stop_hit=(ll<=pos["stop"] or o<=pos["stop"]) if side==1 else (hh>=pos["stop"] or o>=pos["stop"])
            target_hit=(hh>=pos["target"] or o>=pos["target"]) if side==1 else (ll<=pos["target"] or o<=pos["target"])
            # Gap-aware fills: stop fills at the worse of open/stop; target limit gets the better of open/target.
            # If both levels are touched in one candle, conservatively assume stop first.
            exit_price=None; reason=None
            if stop_hit:
                exit_price=min(o,pos["stop"]) if side==1 else max(o,pos["stop"])
                reason="stop"
            elif target_hit:
                exit_price=max(o,pos["target"]) if side==1 else min(o,pos["target"])
                reason="target"
            elif age>=36 or (kind=="trend" and ((side==1 and cc<e20[i]) or (side==-1 and cc>e20[i]))):
                exit_price=rows[i+1][1]; reason="signal_or_time"
            if exit_price is not None:
                entry=pos["entry"]*(1+side*SLIP); out=exit_price*(1-side*SLIP)
                net=side*(out-entry)/entry-2*FEE
                trades.append({"time":pos["time"],"net":net,"reason":reason})
                pos=None
                closed_this_bar=True
        # Avoid closing and reopening at the same candle boundary on the same signal.
        if pos is None and not closed_this_bar:
            side=signal(kind,i,z)
            if side:
                entry=rows[i+1][1]; risk=1.5*a[i]
                if risk>0:
                    pos={"side":side,"entry":entry,"i":i+1,"time":rows[i+1][0],
                         "stop":entry-side*risk,"target":entry+side*3*risk}
    # Close any remaining position at the final available close; do not silently discard it.
    if pos:
        side=pos["side"]; exit_price=rows[-1][4]
        entry=pos["entry"]*(1+side*SLIP); out=exit_price*(1-side*SLIP)
        net=side*(out-entry)/entry-2*FEE
        trades.append({"time":pos["time"],"net":net,"reason":"end_of_data"})
    return trades

def buy_hold(rows, lo_year, hi_year):
    selected=[x for x in rows if lo_year<=datetime.fromtimestamp(x[0]/1000,tz=timezone.utc).year<=hi_year]
    if len(selected)<2: return None
    first,last=selected[0][1],selected[-1][4]
    # Long-only 1x benchmark, with the same round-trip fee/slippage assumption.
    entry=first*(1+SLIP); out=last*(1-SLIP)
    return round(100*((out-entry)/entry-2*FEE),2)

def metrics(trades, lo_year, hi_year):
    t=[x for x in trades if lo_year<=datetime.fromtimestamp(x["time"]/1000,tz=timezone.utc).year<=hi_year]
    if not t: return {"n":0}
    vals=[x["net"] for x in t]; wins=[x for x in vals if x>0]; losses=[x for x in vals if x<0]
    eq=peak=1.; dd=0.
    for x in vals:
        eq*=1+x; peak=max(peak,eq); dd=min(dd,eq/peak-1)
    return {"n":len(t),"win_pct":round(100*len(wins)/len(t),2),
            "net_compound_pct":round(100*(eq-1),2),
            "profit_factor":round(sum(wins)/abs(sum(losses)),4) if losses else "inf",
            "max_drawdown_pct":round(100*dd,2),
            "avg_trade_pct":round(100*sum(vals)/len(vals),4),
            "stop_target_time_exits":{k:sum(x["reason"]==k for x in t) for k in ("stop","target","signal_or_time")}}

def main():
    rows,missing=load()
    print(f"DATA_SUMMARY bars={len(rows)} first={datetime.fromtimestamp(rows[0][0]/1000,tz=timezone.utc)} last={datetime.fromtimestamp(rows[-1][0]/1000,tz=timezone.utc)} missing_months={len(missing)}")
    if missing: print("MISSING_MONTHS "+",".join(missing))
    if len(rows)<200000 or missing: raise RuntimeError("Incomplete 5m history; no performance conclusion allowed")
    z=indicators(rows)
    for kind in ("trend","reversion","breakout","pullback"):
        t=run(kind,rows,z)
        print(f"STRATEGY {kind} total_trades={len(t)}")
        print("TRAIN_2022_2023",metrics(t,2022,2023))
        print("VALIDATION_2024",metrics(t,2024,2024))
        print("OOS_2025_2026",metrics(t,2025,2026))
        print("BUY_HOLD_BENCHMARK net_pct train=",buy_hold(rows,2022,2023),
              "validation=",buy_hold(rows,2024,2024),"oos=",buy_hold(rows,2025,2026))
        if len(t)<200: print("WARNING insufficient total trades for reliable evaluation")
    print("COSTS fee=0.04%/side slippage=0.02%/side leverage=1x funding=excluded (optimistic); gap-aware stop/target fills; final open position force-closed")
    print("RULES fixed: entry next 5m open; ATR14 stop=1.5x; target=3x; max hold=36 bars; stop-first on same-bar stop/target; one position per strategy; no parameter optimization")
if __name__=="__main__": main()
