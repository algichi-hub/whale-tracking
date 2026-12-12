"""Bounded staged acquisition. Counts executed perpetual orders, not fills."""
from . import core

DAY=86400000

def perpetual(f):
    c=f["coin"]
    return not c.startswith(("@","#")) and "/" not in c

def identities(fills):
    return {(f["coin"],str(f["oid"])) for f in fills if perpetual(f) and f.get("oid") is not None}

def screen(store,wallet,end,cfg,previous=None):
    windows=cfg["windows"]
    days=(7,30,60,90)
    for d in days:
        if not isinstance(windows[str(d)]["max_orders"],int) or windows[str(d)]["max_orders"]<1:
            raise ValueError("Invalid maximum orders")
    minimum=windows["90"]["min_orders"]
    if not 0<=minimum<=windows["90"]["max_orders"]:
        raise ValueError("Invalid minimum orders")
    cap=cfg.get("max_pages_per_window",6)
    if not isinstance(cap,int) or cap<1: raise ValueError("Invalid page cap")
    known={}
    start=end-90*DAY
    for f in store.get("fills_archive:"+wallet) or []:
        if start<=int(f["time"])<=end:
            known[(f["coin"],str(f["tid"]))]=f
    counts={}; pages=0; complete=True
    # Prior finished sweep can be reused for intervals wholly inside it, but
    # cannot establish true coverage beyond the public API's retention limits.
    audit=(previous or {}).get("fill_audit",{})
    reuse=bool(previous and audit.get("sweep_finished") and not audit.get("retention_limit_possible"))
    upper=end
    def result(status,reason):
        return dict(status=status,reason=reason,counts=counts,pages=pages,
                    fills=list(known.values()),sweep_finished=complete)
    for d in days:
        lower=end-d*DAY
        limit=windows[str(d)]["max_orders"]
        def count():
            return len(identities(f for f in known.values() if lower<=int(f["time"])<=end))
        counts[str(d)]=count()
        if counts[str(d)]>limit:
            return result("EXCLUDED","max_orders_"+str(d))
        # Fetch only portions not already swept; adjacent intervals use an
        # inclusive shared boundary and deduplicate by market + execution ID.
        intervals=[(lower,upper)]
        if reuse:
            a,b=previous["start"],previous["end"]
            intervals=[]
            if lower<a: intervals.append((lower,min(upper,a-1)))
            if upper>b: intervals.append((max(lower,b+1),upper))
        used=0
        for lo,hi in intervals:
            cursor=lo
            while cursor<=hi:
                if used>=cap:
                    complete=False
                    return result("INDETERMINATE","page_budget_"+str(d))
                page=core.free_request(store,{"type":"userFillsByTime","user":wallet,
                    "startTime":cursor,"endTime":hi,"aggregateByTime":False},True)
                if not isinstance(page,list) or any(not cursor<=int(f["time"])<=hi for f in page):
                    raise ValueError("Unexpected prefilter fills response")
                used+=1; pages+=1
                for f in page: known[(f["coin"],str(f["tid"]))]=f
                counts[str(d)]=count()
                if counts[str(d)]>limit:
                    return result("EXCLUDED","max_orders_"+str(d))
                if len(page)<2000: break
                latest=max(int(f["time"]) for f in page)
                if latest<=cursor:
                    complete=False
                    return result("INDETERMINATE","pagination_boundary_"+str(d))
                cursor=latest
        upper=lower-1
    # Public fills do not certify 90-day coverage. Never label an observed
    # count below the minimum a proven exclusion.
    if counts["90"]<minimum:
        return result("INDETERMINATE","minimum_not_verified")
    if any(perpetual(f) and f.get("oid") is None for f in known.values()):
        return result("INDETERMINATE","missing_order_ids")
    return result("COMPATIBLE","observed_limits")
