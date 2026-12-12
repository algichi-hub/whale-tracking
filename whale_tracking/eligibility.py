"""Offline eligibility and transparent provisional scoring."""
from math import isfinite
from statistics import median
from .core import native_fill,reconstruct
from .advanced import analyze
from .portfolio_history import portfolio_window
DAY=86400000

def validate(cfg):
    if cfg["version"]!=1: raise ValueError("Unsupported configuration version")
    known=set(cfg["profiles"]["copytrade"])
    for name,rules in cfg["profiles"].items():
        if set(rules)!=known: raise ValueError("Profile filters differ: "+name)
        for key,r in rules.items():
            if type(r["enabled"]) is not bool or r["op"] not in ("min","max") or not isfinite(r["value"]):
                raise ValueError("Invalid rule "+key)
    for weights in (cfg["weights"],cfg["conviction"]["weights"]):
        if any(type(x) not in (int,float) or not isfinite(x) or x<0 for x in weights.values()) or abs(sum(weights.values())-100)>1e-8:
            raise ValueError("Weights must sum to 100")
    if set(cfg["weights"])!=set(cfg["normalization"]): raise ValueError("Normalization keys differ")
    if "cts" in cfg:
        grouped=[k for keys in cfg["cts"]["groups"].values() for k in keys]
        if len(grouped)!=len(set(grouped)) or set(grouped)!=set(cfg["weights"]): raise ValueError("CTS groups must partition weights")
    for a,b in cfg["normalization"].values():
        if not isfinite(a) or not isfinite(b) or a==b: raise ValueError("Invalid normalization")
    a=cfg["anticipation"]; s=cfg["simulation"]; c=cfg["conviction"]
    if not 0<a["train_fraction"]<1 or a["confidence_k"]<=0 or a["min_controls"]<1 or a["horizon_hours"]<1: raise ValueError("Invalid anticipation")
    if not 0<s["allocation"]<=1 or s["capital"]<=0 or not 1<=s["leverage"]<=20 or not 0<s["maintenance_margin"]<1/s["leverage"]: raise ValueError("Invalid simulation")
    if any(s[k]<0 for k in ("cost_bps","slippage_bps","funding_bps_8h","delay_hours")) or min(s[k] for k in ("stop_pct","take_pct","min_order","horizon_hours"))<=0: raise ValueError("Invalid simulation costs or limits")
    if c["min_pct"]<=0 or c["min_usd"]<=0 or not c["windows"] or any(type(x) is not int or x<1 for x in c["windows"]): raise ValueError("Invalid conviction")
    return cfg

def metrics(raw):
    end=raw["end"]; start=end-90*DAY
    fs=[f for f in raw["fills"] if native_fill(f) and start<=int(f["time"])<=end]
    verified=bool(raw.get("coverage_verified")) and raw["start"]<=start
    a=analyze(dict(raw, start=start, fills=fs)); trades,adds,_=reconstruct(fs)
    order=lambda f:(f["coin"],f.get("oid",f["tid"]))
    count=lambda days:len({order(f) for f in fs if int(f["time"])>=end-days*DAY})
    pnl=[t["pnl"] for t in trades]; wins=sorted((p for p in pnl if p>0),reverse=True); losses=-sum(p for p in pnl if p<0)
    alltime=a["portfolio"].get("allTime",{})
    btc=a["by_asset"].get("BTC",{})
    m=dict(orders_7d=count(7),orders_30d=count(30),orders_90d=count(90),
        active_days=len({int(f["time"])//DAY for f in fs}),
        active_weeks=len({(end-int(f["time"]))//(7*DAY) for f in fs}),
        last_activity_days=(end-max(int(f["time"]) for f in fs))/DAY if fs else None,
        median_hold_hours=median((t["close"]-t["open"])/3600000 for t in trades) if trades else None,
        pnl_30d=a["portfolio"].get("perpMonth",{}).get("pnl_change"),
        pnl_90d=None,win_rate=a["win_rate"],profit_factor=a["profit_factor"],
        positive_blocks=sum(b["pnl"]>0 for b in a["blocks"]) if verified else None,
        trimmed_pf=(sum(wins)-wins[0])/losses if wins and losses else None,
        best_share=wins[0]/sum(wins) if wins else None,equity=alltime.get("equity_last"),
        perp_equity=a["snapshot"]["perp_equity"],exposure=a["snapshot"]["exposure_multiple"],
        drawdown_30d=None,drawdown_90d=None,historical_exposure=None,liquidations=None,
        adverse_ratio=sum(x["adverse"] for x in adds)/len(adds) if adds else None,
        coverage=1 if verified else None,btc_ratio=len({order(f) for f in fs if f["coin"]=="BTC"})/count(90) if count(90) else None,
        btc_pf=btc.get("profit_factor"),btc_pnl=btc.get("pnl"),expectancy_bps=a.get("net_bps"))
    portfolio, audit=portfolio_window(raw)
    m.update(portfolio)
    m["quality"]={k:"ESTIMATED" if v is not None else "UNKNOWN" for k,v in portfolio.items()}
    m["portfolio_audit"]=audit
    from .hyperdash_pnl import approved_metrics
    premium,premium_audit=approved_metrics(raw)
    if premium_audit is not None:
        m.update(premium)
        m["quality"].update({k:"ESTIMATED" for k in premium})
        m["hyperdash_pnl_audit"]=premium_audit
    # Incomplete counts are lower bounds; missing coverage cannot prove a max or minimum.
    return m,verified

def admission(m,rules,verified):
    checks={}
    uncertain={"orders_7d","orders_30d","orders_90d","active_days","active_weeks","last_activity_days","median_hold_hours","win_rate","profit_factor","trimmed_pf","best_share","adverse_ratio","btc_ratio","btc_pf","btc_pnl"}
    for key,r in rules.items():
        metric=r["metric"]; v=m.get(metric); target=r["value"]
        if not r["enabled"]: status="DISABLED"
        elif v is None: status="UNKNOWN"
        elif m.get("quality",{}).get(metric)=="ESTIMATED":
            status="UNKNOWN"
        elif not verified and metric in uncertain:
            lower=metric.startswith("orders_") or metric in ("active_days","active_weeks")
            status=("FAIL" if r["op"]=="max" and v>target else "PASS" if r["op"]=="min" and v>=target else "UNKNOWN") if lower else ("PASS" if metric=="last_activity_days" and r["op"]=="max" and v<=target else "UNKNOWN")
        else: status="PASS" if (v>=target if r["op"]=="min" else v<=target) else "FAIL"
        checks[key]=dict(status=status,observed=v,threshold=target,metric=metric,operator=r["op"],quality=m.get("quality",{}).get(metric) or ("UNKNOWN" if v is None else "LOWER_BOUND" if not verified and (metric.startswith("orders_") or metric in ("active_days","active_weeks")) else "UPPER_BOUND" if not verified and metric=="last_activity_days" else "ESTIMATED" if not verified and metric in uncertain else "VERIFIED"))
    statuses={r["status"] for r in checks.values()}
    return dict(status="NOT_ELIGIBLE" if "FAIL" in statuses else "REVIEW_REQUIRED" if "UNKNOWN" in statuses else "ELIGIBLE",checks=checks)

def norm(v,a,b):
    return max(0,min(100,100*(v-a)/(b-a)))

def copy_score(m,cfg,verified=True):
    """Fixed denominator, with separate observed and evidence-aware bounds."""
    weights=cfg["weights"]
    components={}; details={}
    for k,w in weights.items():
        v=m.get(k)
        a,b=cfg["normalization"][k]
        s=norm(v,a,b) if v is not None and isfinite(v) else None
        quality="UNKNOWN" if s is None else "VERIFIED" if verified else "ESTIMATED"
        # Current snapshot exposure is directly observed, not historical leverage.
        if s is not None: quality=m.get("quality",{}).get(k,quality)
        if s is not None and k=="exposure": quality="SNAPSHOT"
        if s is not None and k=="orders_7d" and not verified: quality="LOWER_BOUND"
        lo=hi=0
        if w:
            if s is None: hi=w
            elif quality in ("VERIFIED","SNAPSHOT"): lo=hi=w*s/100
            elif quality=="LOWER_BOUND" and b<a: hi=w*s/100
            else: hi=w
        components[k]=s
        details[k]=dict(value=v,weight=w,score=s,quality=quality,
            contribution=None if s is None else w*s/100,lower_bound=lo,upper_bound=hi,
            normalization=[a,b])
    available=sum(w for k,w in weights.items() if components[k] is not None)
    value=sum(w*components[k]/100 for k,w in weights.items() if components[k] is not None)
    lo=sum(d["lower_bound"] for d in details.values()); hi=sum(d["upper_bound"] for d in details.values())
    trusted=sum(d["weight"] for d in details.values() if d["quality"] in ("VERIFIED","SNAPSHOT"))
    groups={}
    for name,keys in cfg.get("cts",{}).get("groups",{}).items():
        group=[details[k] for k in keys]
        groups[name]=dict(weight=sum(d["weight"] for d in group),
            contribution=sum(d["contribution"] or 0 for d in group),
            coverage=sum(d["weight"] for d in group if d["score"] is not None),
            lower_bound=sum(d["lower_bound"] for d in group),upper_bound=sum(d["upper_bound"] for d in group))
    return dict(score=value if trusted==100 and verified else None,
        observed_only_score=100*value/available if available else None,
        provisional_points=value,lower_bound=lo,upper_bound=hi,coverage_pct=available,
        verified_coverage_pct=trusted,components=components,details=details,groups=groups,
        status="COMPLETE" if trusted==100 and verified else "PROVISIONAL")
