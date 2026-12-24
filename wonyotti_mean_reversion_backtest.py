#!/usr/bin/env python3
"""Research-only Wonyotti-style mean-reversion approximation; never places orders."""
import math, time
from datetime import datetime, timezone
import requests

# Spot OHLCV proxy: USD-M futures endpoint returns HTTP 451 on the GitHub runner.
# This is not a futures backtest and excludes funding/basis effects.
API = "https://data-api.binance.vision/api/v3/klines"
SYMBOL = "BTCUSDT"
START = int(datetime(2020, 1, 1, tzinfo=timezone.utc).timestamp() * 1000)
END = int(datetime(2026, 12, 1, tzinfo=timezone.utc).timestamp() * 1000)
ROUND_TRIP_COST = 0.0012
ENTRY_SLIPPAGE = 0.0002
STOP_PCT = 0.04
S = requests.Session()
S.headers["User-Agent"] = "Robat-Wonyotti-Research/1.2"

def fetch(interval):
    rows, cursor = [], START
    while cursor < END:
        r = S.get(API, params={"symbol": SYMBOL, "interval": interval,
                               "startTime": cursor, "endTime": END, "limit": 1000}, timeout=30)
        r.raise_for_status()
        batch = r.json()
        if not batch: break
        rows.extend((int(x[0]), float(x[1]), float(x[2]), float(x[3]), float(x[4])) for x in batch)
        nxt = int(batch[-1][0]) + 1
        if nxt <= cursor: raise RuntimeError("Pagination stalled")
        cursor = nxt
        if len(batch) < 1000: break
        time.sleep(0.08)
    if not rows: raise RuntimeError(f"No {interval} data returned")
    print(f"DATA {interval}: {len(rows)} bars; {datetime.fromtimestamp(rows[0][0]/1000, timezone.utc)} -> {datetime.fromtimestamp(rows[-1][0]/1000, timezone.utc)}", flush=True)
    return rows

def ema(v, n):
    out, a, prev = [None]*len(v), 2/(n+1), None
    for i, x in enumerate(v):
        prev = x if prev is None else a*x + (1-a)*prev
        if i >= n-1: out[i] = prev
    return out

def rsi(v, n=14):
    out = [None]*len(v)
    if len(v) <= n: return out
    gains = [max(v[i]-v[i-1], 0) for i in range(1,len(v))]
    losses = [max(v[i-1]-v[i], 0) for i in range(1,len(v))]
    ag, al = sum(gains[:n])/n, sum(losses[:n])/n
    out[n] = 100 if al == 0 else 100-100/(1+ag/al)
    for i in range(n+1,len(v)):
        ag, al = (ag*(n-1)+gains[i-1])/n, (al*(n-1)+losses[i-1])/n
        out[i] = 100 if al == 0 else 100-100/(1+ag/al)
    return out

def bands(v, n=20, mult=2):
    mid, up, low = [None]*len(v), [None]*len(v), [None]*len(v)
    for i in range(n-1,len(v)):
        w=v[i-n+1:i+1]; m=sum(w)/n
        sd=math.sqrt(sum((x-m)**2 for x in w)/n)
        mid[i],up[i],low[i]=m,m+mult*sd,m-mult*sd
    return mid,up,low

def make_maps(h4,h1):
    h1ema=ema([x[4] for x in h1],20)
    h1close={x[0]+3600000:(x[4],h1ema[i]) for i,x in enumerate(h1) if h1ema[i] is not None}
    c=[x[4] for x in h4]; rr=rsi(c); mid,up,low=bands(c)
    signals, mids = {}, {}
    for i,b in enumerate(h4):
        t=b[0]+4*3600000
        if mid[i] is None: continue
        mids[t]=mid[i]
        h=h1close.get(t)
        if h is None: continue
        hc,he=h
        if b[3] <= low[i] and rr[i] < 40 and hc > he: signals[t]="LONG"
        elif b[2] >= up[i] and rr[i] > 60 and hc < he: signals[t]="SHORT"
    return signals,mids

def backtest(h1,signals,mids):
    pos=None; trades=[]
    for ts,op,hi,lo,cl in h1:
        if pos:
            side,entry,stop=pos["side"],pos["entry"],pos["stop"]
            reason=px=None
            if side=="LONG" and lo<=stop: reason,px="STOP",stop
            elif side=="SHORT" and hi>=stop: reason,px="STOP",stop
            if reason is None and ts in mids:
                target=mids[ts]
                if side=="LONG" and hi>=target: reason,px="MID_BB",target
                elif side=="SHORT" and lo<=target: reason,px="MID_BB",target
            if reason:
                gross=px/entry-1 if side=="LONG" else entry/px-1
                trades.append((pos["entry_ts"],ts,side,gross-ROUND_TRIP_COST,reason))
                pos=None
        if pos is None and ts in signals:
            side=signals[ts]
            entry=op*(1+ENTRY_SLIPPAGE if side=="LONG" else 1-ENTRY_SLIPPAGE)
            stop=entry*(1-STOP_PCT if side=="LONG" else 1+STOP_PCT)
            pos={"side":side,"entry":entry,"stop":stop,"entry_ts":ts}
    if pos:
        px=h1[-1][4]; side=pos["side"]; entry=pos["entry"]
        gross=px/entry-1 if side=="LONG" else entry/px-1
        trades.append((pos["entry_ts"],h1[-1][0],side,gross-ROUND_TRIP_COST,"END"))
    return trades

def report(label,trades,start,end):
    ts=[t for t in trades if start<=t[0]<end]
    if not ts:
        print(f"RESULT {label}: trades=0",flush=True); return
    wins=[t[3] for t in ts if t[3]>0]; losses=[t[3] for t in ts if t[3]<=0]
    gp,gl=sum(wins),-sum(losses); pf=gp/gl if gl else float("inf")
    eq,peak,dd=1.0,1.0,0.0
    for t in ts:
        eq*=1+t[3]; peak=max(peak,eq); dd=min(dd,eq/peak-1)
    print(f"RESULT {label}: trades={len(ts)} win={100*len(wins)/len(ts):.1f}% PF={pf:.3f} net={100*(eq-1):.2f}% maxDD={100*dd:.2f}% avgTrade={100*sum(t[3] for t in ts)/len(ts):.3f}% longs={sum(t[2]=='LONG' for t in ts)} shorts={sum(t[2]=='SHORT' for t in ts)}",flush=True)

def main():
    h4,h1=fetch("4h"),fetch("1h")
    if len(h4)<1000 or len(h1)<4000: raise RuntimeError("Insufficient candles")
    signals,mids=make_maps(h4,h1)
    trades=backtest(h1,signals,mids)
    print(f"TOTAL signals={len(signals)} completed_trades={len(trades)}",flush=True)
    cuts=[
      ("TRAIN_2020_2023",datetime(2020,1,1,tzinfo=timezone.utc),datetime(2024,1,1,tzinfo=timezone.utc)),
      ("VALIDATION_2024",datetime(2024,1,1,tzinfo=timezone.utc),datetime(2025,1,1,tzinfo=timezone.utc)),
      ("OOS_2025_2026",datetime(2025,1,1,tzinfo=timezone.utc),datetime(2026,12,1,tzinfo=timezone.utc))]
    for name,a,b in cuts: report(name,trades,int(a.timestamp()*1000),int(b.timestamp()*1000))
    print("DATA CAVEAT: Binance spot candles are used as a proxy because USD-M futures endpoint returned HTTP 451; this does not reproduce BitMEX perpetual execution, funding, maker fills, or order queue. RULES: 4h BB(20,2) touch + RSI14 <40/>60 + 1h close aligned with EMA20; enter next 1h open; exit when 1h range touches latest completed 4h BB midline; stop 4%; 1x; one position; no averaging down; 0.12% round-trip costs + 0.02% entry slippage. Research approximation only, not Wonyotti's actual strategy.",flush=True)

if __name__=="__main__": main()
