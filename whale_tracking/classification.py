"""Objective labels with explicit boundaries and provenance."""
from collections import Counter
from math import isfinite
from .core import native_fill

def validate_classification(cfg):
    if cfg["version"]!=1 or type(cfg["min_predictive_clusters"]) is not int or cfg["min_predictive_clusters"]<1:
        raise ValueError("Invalid classification version or sample threshold")
    for name,d in cfg["dimensions"].items():
        if type(d["enabled"]) is not bool or not isinstance(d["metric"],str): raise ValueError(name)
        ranges=d["ranges"]
        if not ranges or ranges[-1]["upper"] is not None: raise ValueError("Missing open upper range: "+name)
        previous=-float("inf")
        for i,r in enumerate(ranges):
            u=r["upper"]
            if type(r["inclusive"]) is not bool or not r["label"]: raise ValueError(name)
            if u is None:
                if i!=len(ranges)-1: raise ValueError(name)
            elif not isfinite(u) or u<=previous: raise ValueError("Unordered ranges: "+name)
            else: previous=u
    return cfg

def bucket(value,ranges):
    if value is None or not isfinite(value): return None
    for r in ranges:
        u=r["upper"]
        if u is None or value<u or (r["inclusive"] and value==u): return r["label"]
    return None

def order_features(raw):
    end=raw["end"]; start=end-90*86400000
    orders={}
    for f in raw["fills"]:
        t=int(f["time"])
        if not native_fill(f) or not start<=t<=end: continue
        key=(f["coin"],f.get("oid",f["tid"]))
        orders[key]=min(t,orders.get(key,t))
    assets=Counter(k[0] for k in orders)
    hours=Counter(t//3600000%24 for t in orders.values())
    asset=min(assets,key=lambda k:(-assets[k],k)) if assets else None
    hour=min(hours,key=lambda k:(-hours[k],k)) if hours else None
    return dict(average_weekly_orders_90d=len(orders)*7/90,main_asset=asset,
        main_asset_ratio=assets[asset]/len(orders) if asset else None,
        dominant_hour_utc=hour,dominant_hour_ratio=hours[hour]/len(orders) if hour is not None else None,
        long_exposure_ratio=None)

def classify(metrics,score,studies,cfg,verified=False):
    values=dict(metrics,cts=score.get("score") if verified else None)
    labels={}
    for name,d in cfg["dimensions"].items():
        k=d["metric"]; v=values.get(k)
        label=bucket(v,d["ranges"]) if d["enabled"] else None
        quality=metrics.get("quality",{}).get(k,"VERIFIED" if verified else "ESTIMATED")
        if name=="global" and label is None: quality="UNKNOWN"
        labels[name]=dict(label=label,value=v,metric=k,
            status="DISABLED" if not d["enabled"] else "UNKNOWN" if label is None else quality)
    predictive=[]
    for kind,study in studies.items():
        h=study["holdout"]; train=study["train"]
        if h["mean_excess_bps"] is not None and h["mean_excess_bps"]>0 and h["mean_net_bps"]>0:
            qualified=verified and h["cluster_n"]>=cfg["min_predictive_clusters"] and train["cluster_n"]>=cfg["min_predictive_clusters"] and (train["mean_excess_bps"] or 0)>0
            predictive.append(dict(label="BTC "+kind+" "+str(study["horizon_hours"])+"H predictor",
                status="SUPPORTED_HEURISTIC" if qualified else "EXPERIMENTAL",clusters=h["cluster_n"],
                excess_bps=h["mean_excess_bps"]))
    return dict(dimensions=labels,predictive=predictive)
