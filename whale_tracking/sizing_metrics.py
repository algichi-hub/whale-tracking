"""Supplementary sizing KPIs; historical equity is an estimate, never current equity."""
from bisect import bisect_right
from collections import defaultdict
from math import isfinite, ceil
from statistics import mean

DAY = 86400000
def perp(coin):
    return not coin.startswith(("@", "#")) and "/" not in coin

def positive(v):
    try:
        v=float(v)
        return v if isfinite(v) and v>0 else None
    except (TypeError, ValueError):
        return None

def summary(values, total):
    a=sorted(values)
    def pct(p):
        if not a: return None
        k=(len(a)-1)*p
        i=int(k)
        return a[i]+(a[min(i+1,len(a)-1)]-a[i])*(k-i)
    return dict(minimum=a[0] if a else None, maximum=a[-1] if a else None,
        mean=mean(a) if a else None, **{"p"+str(p):pct(p/100) for p in (10,25,50,75,90)},
        sample_count=len(a), total_count=total, coverage_pct=100*len(a)/total if total else None,
        quality="ESTIMATED" if a else "UNKNOWN")

def sizing(raw, capital=299., allocation=1/3, minimum=10., max_equity_age_hours=24):
    if not all(positive(v) for v in (capital,allocation,minimum,max_equity_age_hours)) or allocation>1:
        raise ValueError("Invalid sizing parameters")
    # Account-level equity, not native-only perp equity. No future samples.
    samples={}
    for name in ("allTime","month","week","day"):
        for t,v in dict(raw.get("portfolio",[])).get(name,{}).get("accountValueHistory",[]):
            samples[int(t)]=positive(v)
    times=sorted(samples)
    # Only use provider observations when the wallet's scope has been explicitly approved.
    premium={int(t):positive(v) for t,v in raw.get('hyperdash_equity',[]) if raw.get('hyperdash_equity_approved') and raw.get('hyperdash_equity_quality_status') not in ('NEGATIVE_EQUITY','DATA_QUALITY_ERROR')}
    premium_times=sorted(premium)
    def equity(t):
        j=bisect_right(premium_times,t)-1
        i=bisect_right(times,t)-1
        if j>=0 and t-premium_times[j]<=min(2,max_equity_age_hours)*3600000:
            v=premium[premium_times[j]]
            # Never divide by zero, negative or near-zero historical observations.
            if v is not None and v>=1: return v
            return None
        v=samples[times[i]] if i>=0 and t-times[i]<=max_equity_age_hours*3600000 else None
        return v if v is not None and v>=1 else None
    end=int(raw["end"])
    margin_samples=raw.get("historical_position_margins",[])
    orders=defaultdict(list)
    for f in raw["fills"]:
        if perp(f["coin"]) and int(f["time"])<=end:
            oid=f.get("oid")
            if oid is not None: orders[(f["coin"],str(oid))].append(f)
    result=[]
    for days in (30,60,90):
        for scope in ("native","hip3","all_perps"):
            rpp=[]; rop=[]; rmp=[]; pos_total=0; order_total=0; missing_id=0; boundary_orders=0
            start=end-days*DAY
            def includes(c):
                return scope=="all_perps" or (":" in c)==(scope=="hip3")
            for f in raw["fills"]:
                if perp(f["coin"]) and includes(f["coin"]) and start<=int(f["time"])<=end and f.get("oid") is None:
                    missing_id+=1
            for (coin,oid),fs in orders.items():
                if not includes(coin): continue
                t=min(int(f["time"]) for f in fs)
                if t<start:
                    if any(int(f["time"])>=start for f in fs): boundary_orders+=1
                    continue
                if t>end: continue
                order_total+=1
                e=equity(t)
                if e is not None:
                    rop.append(sum(float(f["sz"])*float(f["px"]) for f in fs)/e)
                for f in fs:
                    # Post-fill marked position; execution price is only a proxy.
                    pos_total+=1
                    ef=equity(int(f["time"]))
                    if ef is not None:
                        size=abs(float(f["startPosition"])+float(f["sz"])*(1 if f["side"]=="B" else -1))
                        rpp.append(size*float(f["px"])/ef)
            # Only actual timestamped margin observations qualify; never infer leverage.
            margin_total=0
            for obs in margin_samples:
                t=int(obs["time"])
                if not start<=t<=end or not perp(obs["coin"]) or not includes(obs["coin"]): continue
                margin_total+=1
                e=equity(t); margin=obs.get("margin_usd")
                if e is not None and margin is not None and isfinite(float(margin)) and float(margin)>=0:
                    rmp.append(float(margin)/e)
            thresholds=sorted(minimum/(allocation*r) for r in rop if r>0)
            valid=len(rop); replicated=sum(capital*allocation*r>=minimum for r in rop)
            def cmr(p):
                # Conservative target uses all observed identifiable orders.
                rank=ceil(p*order_total)
                return thresholds[rank-1] if rank and rank<=len(thresholds) and not missing_id else None
            result.append(dict(window_days=days,scope=scope,RPP=summary(rpp,pos_total),
                ROP=summary(rop,order_total),RMP=summary(rmp,margin_total),
                CMR={"p50":cmr(.5),"p75":cmr(.75),"p90":cmr(.9)},
                POR=100*replicated/order_total if order_total and valid==order_total and not missing_id else None,
                por_lower_bound=100*replicated/order_total if order_total and not missing_id else None,
                por_valid_orders_pct=100*replicated/valid if valid else None,
                capital_usd=capital,allocation=allocation,min_order_usd=minimum,
                total_orders=order_total,valid_orders=valid,replicable_orders=replicated,
                fills_missing_order_id=missing_id,boundary_orders_excluded=boundary_orders,coverage_pct=100*valid/order_total if order_total else None,
                coverage_verified=bool(raw.get("coverage_verified")) and raw["start"]<=start,
                equity_method=("approved Hyperdash account-value (max 2h) then Hyperliquid all-account (bounded age); min 1 USD" if premium else "latest prior sampled all-account equity, bounded age; min 1 USD"),
                position_method="post-fill nominal at execution price; not time weighted"))
    return result
