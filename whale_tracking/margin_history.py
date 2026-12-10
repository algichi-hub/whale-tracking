"""Capture observed position margin; no historical leverage inference."""
from math import isfinite
from .sizing_metrics import perp

def observations(state, observed_ms, dex=""):
    result=[]
    for item in state.get("assetPositions",[]):
        p=item["position"]; coin=p["coin"]
        if dex and ":" not in coin: coin=dex+":"+coin
        if not perp(coin): continue
        margin=p.get("marginUsed")
        if margin is not None:
            margin=float(margin)
            if not isfinite(margin) or margin<0: margin=None
        result.append(dict(time=int(observed_ms),coin=coin,margin_usd=margin))
    return result
