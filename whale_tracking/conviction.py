"""Cumulative exposure signals and causal conviction components."""
from collections import deque
from statistics import median
from .core import ordered_fills
from .market_data import HOUR
from .eligibility import norm

def cumulative(fills,cfg):
    history=deque(); result=[]; prev=None; episode=0; last_signal=None
    windows=sorted(set(cfg["windows"])); opening=None
    for coin,f in ordered_fills(fills):
        if coin!="BTC": continue
        if f is None: history.clear(); prev=None; opening=None; episode+=1; continue
        from decimal import Decimal as D
        old=D(f["startPosition"]); q=D(f["sz"])*(1 if f["side"]=="B" else -1); new=old+q
        t=int(f["time"]); px=float(f["px"]); oid=f.get("oid",f["tid"])
        if prev is None or prev!=old:
            history.clear(); episode+=1; opening=None
        if old==0 or old*new<0:
            history.clear(); episode+=1; opening=oid
        elif new==0:
            history.clear(); opening=None
        elif oid!=opening:
            # reductions count against the cumulative increase
            history.append((t,float(abs(old)),float(abs(new)),px))
            while history and history[0][0]<t-max(windows)*HOUR: history.popleft()
            if old*q>0:
                matches=[]
                for w in windows:
                    seq=[x for x in history if x[0]>t-w*HOUR]
                    if not seq: continue
                    base=seq[0][1]; delta=float(abs(new))-base
                    if base>0 and delta/base*100>=cfg["min_pct"] and delta*px>=cfg["min_usd"]:
                        matches.append((w,base,delta))
                if matches and (last_signal is None or t-last_signal>=HOUR):
                    w,base,delta=matches[0]
                    result.append(dict(time=t,side=1 if new>0 else -1,kind="cumulative",episode=episode,
                        window_hours=w,matching_windows=[x[0] for x in matches],size_before=base,
                        size_after=float(abs(new)),increase_pct=delta/base*100,added_notional_usd=delta*px,price=px))
                    last_signal=t
                    # Start fresh after detection; avoid reusing the same increment.
                    history.clear()
        prev=new
    return result

def conviction(events,cfg,anticipation_score=None):
    past=[]; result=[]
    for e in sorted(events,key=lambda e:e["time"]):
        amount=e.get("added_notional_usd"); pct=e.get("increase_pct")
        prior=[v for t,v in past if t<e["time"]]
        components=dict(relative=norm(pct,0,100) if pct is not None else None,
            equity=None,unusual=norm(amount/median(prior),1,4) if amount is not None and prior and median(prior)>0 else None,
            anticipation=anticipation_score,context=100 if e.get("adverse_at_start") is False else 0 if e.get("adverse_at_start") is True else None,
            confirmation=None)
        weights=cfg["weights"]; available=sum(w for k,w in weights.items() if components[k] is not None)
        v=sum(w*components[k] for k,w in weights.items() if components[k] is not None)
        result.append(dict(signal=e,score=v/100 if available==100 else None,observed_only_score=v/available if available else None,
            lower_bound=v/100,upper_bound=(v+(100-available)*100)/100,coverage_pct=available,components=components))
        if amount is not None: past.append((e["time"],amount))
    return result
