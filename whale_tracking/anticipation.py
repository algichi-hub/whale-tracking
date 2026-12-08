"""Offline forward-return study of distinct directional position openings."""
import csv
from bisect import bisect_left
from collections import defaultdict
from statistics import mean, median
from .core import ordered_fills

MINUTE=60000

def entries(fills, coin):
    result=[]; seen=set()
    for asset,f in ordered_fills(fills):
        if asset!=coin or f is None: continue
        old=float(f["startPosition"]); q=float(f["sz"])*(1 if f["side"]=="B" else -1)
        new=old+q
        if not new or not (old==0 or old*new<0): continue
        key=(f.get("oid",f["tid"]),1 if new>0 else -1)
        if key in seen: continue
        seen.add(key)
        result.append(dict(time=int(f["time"]),side=key[1],price=float(f["px"])))
    return result

def load_candles(path):
    # CSV close_time_ms is the actual END of the one-minute candle, not its open.
    with open(path,encoding="utf-8-sig",newline="") as f:
        rows=[(int(r["close_time_ms"]),float(r["close"])) for r in csv.DictReader(f)]
    rows.sort()
    if any(t%MINUTE or p<=0 for t,p in rows) or len({t for t,p in rows})!=len(rows):
        raise ValueError("Expected unique minute-end UTC timestamps and positive prices")
    return dict(rows)

def forward_study(events,candles,horizons=(5,15,30,60,240,1440),delay_minutes=1,cost_bps=19):
    """Descriptive event study, not a significance test or copy-trading backtest.
    Exclude overlapping events separately at each horizon; compare signed returns
    to same-side, same-hour controls seven days before/after when available.
    """
    out={}
    for h in horizons:
        samples=[]; until=-1; missing=overlap=0
        for e in sorted(events,key=lambda e:e["time"]):
            t=((e["time"]+MINUTE-1)//MINUTE+delay_minutes)*MINUTE
            end=t+h*MINUTE
            if t<until: overlap+=1; continue
            if t not in candles or end not in candles: missing+=1; continue
            signed=e["side"]*(candles[end]/candles[t]-1)*10000
            controls=[]
            for shift in (-7,7):
                a=t+shift*1440*MINUTE; b=a+h*MINUTE
                if a in candles and b in candles:
                    controls.append(e["side"]*(candles[b]/candles[a]-1)*10000)
            samples.append(dict(entry=e["time"],side=e["side"],execution=t,return_bps=signed,net_bps=signed-cost_bps,control_bps=mean(controls) if controls else None))
            until=end
        paired=[s["return_bps"]-s["control_bps"] for s in samples if s["control_bps"] is not None]
        out[str(h)]=dict(n=len(samples),missing=missing,overlap_excluded=overlap,win_rate=sum(s["net_bps"]>0 for s in samples)/len(samples) if samples else None,mean_net_bps=mean(s["net_bps"] for s in samples) if samples else None,median_net_bps=median(s["net_bps"] for s in samples) if samples else None,paired_n=len(paired),mean_excess_bps=mean(paired) if paired else None,samples=samples)
    return out

if __name__=="__main__":
    import argparse,json
    from pathlib import Path
    from .core import Store
    p=argparse.ArgumentParser()
    p.add_argument("--db",default="data/cache.sqlite")
    p.add_argument("--coin",default="BTC")
    p.add_argument("--candles",required=True)
    p.add_argument("--out",default="reports/anticipation.json")
    p.add_argument("--delay",type=int,default=1)
    p.add_argument("--cost-bps",type=float,default=19)
    a=p.parse_args()
    if a.delay<0 or a.cost_bps<0: p.error("Delay and cost must be nonnegative")
    s=Store(a.db); candles=load_candles(a.candles); rows=[]
    for w in s.wallets():
        raw=s.get("wallet:"+w)
        if raw is not None:
            e=entries(raw["fills"],a.coin)
            rows.append(dict(wallet=w,coin=a.coin,observed_entries=len(e),coverage_verified=False,study=forward_study(e,candles,delay_minutes=a.delay,cost_bps=a.cost_bps)))
    dest=Path(a.out); dest.parent.mkdir(parents=True,exist_ok=True)
    dest.write_text(json.dumps(rows,indent=2),encoding="utf-8")
    print("Report written",len(rows))
