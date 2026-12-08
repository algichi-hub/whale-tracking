"""Causal BTC exposure-increase signals; no network or new dependencies."""
from decimal import Decimal as D
from .core import ordered_fills
from .market_data import HOUR

def expansion_events(fills, coin="BTC", min_pct=25, min_usd=100000):
    """Aggregate contiguous additions in a position episode, within each UTC hour.
    Signal time is the hour END, so no future fills enter a historical decision.
    Thresholds apply to net size increase from the start of the addition burst.
    A reduction, flip, opening, gap or ambiguous fill ends the burst.
    Opening-order partial fills never count as additions.
    """
    if not 0<min_pct or not 0<min_usd:
        raise ValueError("Positive expansion thresholds required")
    result=[]; b=None; previous=None; opening_orders=set(); basis=None
    def flush():
        nonlocal b
        if b is None: return
        added=b["after"]-b["before"]
        pct=added/b["before"]*100
        if pct>=D(str(min_pct)) and b["notional"]>=D(str(min_usd)):
            result.append(dict(time=b["hour"]+HOUR,side=b["side"],kind="expansion",
                first_fill=b["first"],last_fill=b["last"],
                size_before=float(b["before"]),size_after=float(b["after"]),
                added_btc=float(added),increase_pct=float(pct),
                added_notional_usd=float(b["notional"]),price=float(b["notional"]/added),
                orders=len(b["orders"]),fills=b["fills"],
                adverse_at_start=b["adverse"],entry_basis_known=b["basis_known"]))
        b=None
    for asset,f in ordered_fills(fills):
        if asset!=coin: continue
        if f is None:
            flush(); previous=None; opening_orders=set(); basis=None; continue
        old=D(f["startPosition"]); q=D(f["sz"])*(1 if f["side"]=="B" else -1)
        new=old+q; px=D(f["px"]); t=int(f["time"]); hour=t//HOUR*HOUR
        oid=f.get("oid",f["tid"])
        if previous is not None and old!=previous:
            flush(); opening_orders=set(); basis=None
        if old==0 or old*new<0:
            flush(); opening_orders={oid}; basis=px
        elif old*q>0:
            if oid in opening_orders:
                flush()
            else:
                if b is not None and b["hour"]!=hour: flush()
                if b is None:
                    b=dict(hour=hour,first=t,last=t,side=1 if old>0 else -1,
                        before=abs(old),after=abs(old),notional=D(0),orders=set(),fills=0,
                        adverse=None if basis is None else (px-basis)*old<0,
                        basis_known=basis is not None)
                b["after"]=abs(new); b["notional"]+=abs(q)*px
                b["last"]=t; b["orders"].add(oid); b["fills"]+=1
            if basis is not None:
                basis=(abs(old)*basis+abs(q)*px)/abs(new)
        else:
            flush()
            if new==0: basis=None; opening_orders=set()
        previous=new
    flush()
    # Multiple bursts in an hour: retain the first qualifying burst, not the
    # biggest in retrospect. Opposite directions in one hour are ambiguous.
    grouped={}
    for e in result:
        grouped.setdefault(e["time"],[]).append(e)
    return [group[0] for _,group in sorted(grouped.items()) if len({e["side"] for e in group})==1]
