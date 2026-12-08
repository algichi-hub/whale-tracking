"""Causal matched-control BTC event study and held-out evaluation."""
from math import log,sqrt
from statistics import mean,stdev
from .market_data import HOUR
from .anticipation import forward_study

def features(c,t):
    bars=[c.get(t-i*HOUR) for i in range(48,0,-1)]
    if any(b is None for b in bars): return None
    p=[b["c"] for b in bars]; r=[log(b/a) for a,b in zip(p,p[1:])]
    return (log(p[-1]/p[-25]),stdev(r))

def matched_study(events,candles,cfg,cost_bps=19):
    h=cfg["horizon_hours"]; rows=forward_study(events,candles,(h,),cost_bps=cost_bps)[str(h)]["samples"]
    for s in rows:
        t=s["execution"]; f=features(candles,t); controls=[]
        if f is not None:
            for d in range(1,61):
                u=t-d*24*HOUR
                if u+h*HOUR>t: continue
                g=features(candles,u)
                if g is None or any(u+i*HOUR not in candles for i in range(h)): continue
                if (f[0]>=0)!=(g[0]>=0) or not .5<=g[1]/max(f[1],1e-12)<=2: continue
                distance=abs(f[0]-g[0])+abs(f[1]-g[1])*10
                ret=s["side"]*(candles[u+(h-1)*HOUR]["c"]/candles[u]["o"]-1)*10000
                controls.append((distance,u,ret))
        chosen=[]
        for _,u,r in sorted(controls):
            if all(abs(u-v)>=h*HOUR for v,_ in chosen): chosen.append((u,r))
            if len(chosen)==5: break
        s["matched_n"]=len(chosen)
        s["matched_excess_bps"]=s["return_bps"]-mean(r for _,r in chosen) if len(chosen)>=cfg["min_controls"] else None
    # Fixed chronological split, no horizon search on test data.
    cut=int(len(rows)*cfg["train_fraction"]); train=rows[:cut]; test=rows[cut:]
    if test: train=[s for s in train if s["execution"]+h*HOUR<=test[0]["execution"]]
    def summarize(rs):
        valid=[s for s in rs if s["matched_excess_bps"] is not None]
        n=len(valid)
        # One nonoverlapping event per seven-day cluster, a conservative proxy.
        clusters=[]
        for s in valid:
            if not clusters or s["execution"]-clusters[-1]["execution"]>=168*HOUR: clusters.append(s)
        k=len(clusters); confidence=k/(k+cfg["confidence_k"])
        edge=mean(s["matched_excess_bps"] for s in clusters) if k else None
        net=mean(s["net_bps"] for s in clusters) if k else None
        raw=max(0,min(100,50+(edge+net)/20)) if k else None
        return dict(n=len(rs),matched_n=n,cluster_n=k,confidence=confidence,mean_excess_bps=edge,mean_net_bps=net,
                    score=50+(raw-50)*confidence if raw is not None else None)
    return dict(horizon_hours=h,train=summarize(train),holdout=summarize(test),samples=rows,
                limitation="Seven-day clusters are a proxy, not proven independent position episodes; matched controls descriptive.")
