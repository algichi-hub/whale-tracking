"""Sampled portfolio metrics independent of fill retention."""
from bisect import bisect_left
from math import isfinite
DAY=86400000
MAX_GAP=8*DAY

def series(portfolio,name):
    x=dict(portfolio).get(name,{})
    eq={int(t):float(v) for t,v in x.get("accountValueHistory",[])}
    pn={int(t):float(v) for t,v in x.get("pnlHistory",[])}
    return [(t,eq[t],pn[t]) for t in sorted(eq.keys() & pn.keys()) if isfinite(eq[t]) and isfinite(pn[t])]

def point(points,t):
    times=[p[0] for p in points]; i=bisect_left(times,t)
    if i<len(points) and times[i]==t: return points[i]
    if i==0 or i==len(points): return None
    a,b=points[i-1],points[i]
    if b[0]-a[0]>MAX_GAP: return None
    f=(t-a[0])/(b[0]-a[0])
    return (t,a[1]+f*(b[1]-a[1]),a[2]+f*(b[2]-a[2]))

def window(points,start,end):
    a=point(points,start); b=point(points,end)
    if a is None or b is None: return None
    p=[a]+[x for x in points if start<x[0]<end]+[b]
    gaps=[y[0]-x[0] for x,y in zip(p,p[1:])]
    if max(gaps,default=0)>MAX_GAP: return None
    index=peak=1.; dd=0.; valid=True; flow=0.
    for x,y in zip(p,p[1:]):
        pnl=y[2]-x[2]; flow+=y[1]-x[1]-pnl
        # Implied flows are treated as end-of-interval; exact intraperiod timing unknown.
        if x[1]<=0 or y[1]<=0 or 1+pnl/x[1]<=0:
            valid=False; continue
        if valid:
            index*=1+pnl/x[1]; peak=max(peak,index); dd=max(dd,1-index/peak)
            if not isfinite(index): valid=False
    return dict(pnl=b[2]-a[2],drawdown=dd if valid else None,implied_flow=flow,
        samples=len(p),max_gap_days=max(gaps,default=0)/DAY,start=start,end=end)

def portfolio_window(raw):
    points=series(raw["portfolio"],"perpAllTime")
    # Use one PnL series only; different period baselines may differ.
    end=raw["end"]
    if points and points[-1][0]<end and end-points[-1][0]<=DAY:
        end=points[-1][0]
    w90=window(points,end-90*DAY,end); w30=window(points,end-30*DAY,end)
    blocks=[window(points,end-(3-i)*30*DAY,end-(2-i)*30*DAY) for i in range(3)]
    m=dict(pnl_90d=w90["pnl"] if w90 else None,
        drawdown_90d=w90["drawdown"] if w90 else None,
        positive_blocks=sum(b["pnl"]>0 for b in blocks) if all(b is not None for b in blocks) else None)
    if w30: m.update(pnl_30d=w30["pnl"],drawdown_30d=w30["drawdown"])
    return m,dict(source="perpAllTime",quality="ESTIMATED",window_90d=w90,window_30d=w30,blocks=blocks,
        first_sample=points[0][0] if points else None,last_sample=points[-1][0] if points else None,
        end_lag_hours=(raw["end"]-end)/3600000,method="Interpolated boundary PnL; sampled chain-linked returns with implied end-period flows; not exact intraperiod drawdown")
