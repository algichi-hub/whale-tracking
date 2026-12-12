"""Resumable staged acquisition; only executed perpetual orders determine exclusion."""
from . import core

DAY=86400000
DAYS=(7,30,60,90)

def perpetual(f):
    c=f["coin"]
    return not c.startswith(("@","#")) and "/" not in c

def identities(fills):
    return {(f["coin"],str(f["oid"])) for f in fills if perpetual(f) and f.get("oid") is not None}

def merge(intervals):
    out=[]
    for lo,hi in sorted(intervals):
        if lo>hi: continue
        if out and lo<=out[-1][1]+1:
            out[-1][1]=max(out[-1][1],hi)
        else: out.append([lo,hi])
    return out

def gaps(lo,hi,covered):
    cursor=lo
    for a,b in covered:
        if b<cursor: continue
        if a>hi: break
        if a>cursor: yield cursor,min(a-1,hi)
        cursor=max(cursor,b+1)
        if cursor>hi: return
    if cursor<=hi: yield cursor,hi

def screen(store,wallet,end,cfg,previous=None):
    windows=cfg["windows"]
    for d in DAYS:
        if type(windows[str(d)]["max_orders"]) is not int or windows[str(d)]["max_orders"]<1:
            raise ValueError("Invalid maximum orders")
    minimum=windows["90"]["min_orders"]
    if not 0<=minimum<=windows["90"]["max_orders"]: raise ValueError("Invalid minimum orders")
    cap=cfg.get("max_pages_per_window",6)
    total_cap=cfg.get("max_pages_per_wallet",12)
    if any(type(x) is not int or x<1 for x in (cap,total_cap)): raise ValueError("Invalid acquisition budget")
    start=end-90*DAY
    archived=store._fills(wallet,start,end) if hasattr(store,"_fills") else store.get("fills_archive:"+wallet)
    known={(f["coin"],str(f["tid"])):f for f in archived or [] if start<=int(f["time"])<=end}
    durable=hasattr(store,"load_prefilter_progress") and hasattr(store,"save_prefilter_page")
    saved=store.load_prefilter_progress(wallet) if durable else {}
    covered=merge([[max(a,start),min(b,end)] for a,b in saved.get("covered",[])])
    audit=(previous or {}).get("fill_audit",{})
    if previous and audit.get("sweep_finished") and not audit.get("retention_limit_possible"):
        covered=merge(covered+[[max(start,previous["start"]),min(end,previous["end"])]])
    # "covered" records completed API traversal, not proof of historical completeness.
    pages=received=inserted=0
    reused=len(known); completed=[]
    counts={}
    def refresh_counts():
        counts.update({str(d):len(identities(f for f in known.values() if end-d*DAY<=int(f["time"])<=end)) for d in DAYS})
    def excluded():
        return next((d for d in DAYS if counts[str(d)]>windows[str(d)]["max_orders"]),None)
    def result(status,reason):
        return dict(status=status,reason=reason,counts=counts,pages=pages,
            fills=list(known.values()),sweep_finished=len(completed)==len(DAYS),
            windows_completed=completed,coverage_verified=False,observed_fills=len(known),
            reused_fills=reused,network_fills=received,new_fills=inserted,
            covered_intervals=covered,checkpoint_resumed=bool(saved.get("covered")))
    refresh_counts()
    over=excluded()
    if over is not None: return result("EXCLUDED","max_orders_"+str(over))
    upper=end
    for d in DAYS:
        lower=end-d*DAY; used=0
        for lo,hi in list(gaps(lower,upper,covered)):
            cursor=lo
            while cursor<=hi:
                if used>=cap or pages>=total_cap: return result("INDETERMINATE","page_budget_"+str(d))
                page=core.free_request(store,{"type":"userFillsByTime","user":wallet,
                    "startTime":cursor,"endTime":hi,"aggregateByTime":False},True)
                if not isinstance(page,list) or any(not cursor<=int(f["time"])<=hi for f in page):
                    raise ValueError("Unexpected prefilter fills response")
                used+=1; pages+=1; received+=len(page)
                new=[]
                for f in page:
                    k=(f["coin"],str(f["tid"]))
                    if k not in known: new.append(f); inserted+=1
                    known[k]=f
                saturated=len(page)>=2000
                latest=max((int(f["time"]) for f in page),default=cursor)
                # Retain the last millisecond on a full page; other fills may share it.
                boundary=latest-1 if saturated else hi
                covered=merge(covered+[[cursor,boundary]])
                if durable:
                    store.save_prefilter_page(wallet,new,{"version":2,"covered":covered})
                refresh_counts()
                over=excluded()
                if over is not None: return result("EXCLUDED","max_orders_"+str(over))
                if not saturated: break
                if latest<=cursor: return result("INDETERMINATE","pagination_boundary_"+str(d))
                cursor=latest
        completed.append(d); upper=lower-1
    if counts["90"]<minimum: return result("INDETERMINATE","minimum_not_verified")
    if any(perpetual(f) and f.get("oid") is None for f in known.values()):
        return result("INDETERMINATE","missing_order_ids")
    return result("COMPATIBLE","observed_limits")
