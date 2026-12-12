"""Compact order evidence; detailed fills are persisted only after admission.

Trailing windows share an end, so the latest execution per market/order is
sufficient. The evidence watermark prevents using it for an earlier snapshot.
API traversal is not a guarantee of exchange historical completeness.
"""
from . import core
from .prefilter import DAY,DAYS,perpetual,merge,gaps

def order_index(rows,end):
    orders={}; unknown=None
    for f in rows:
        t=int(f["time"])
        if t>end or not perpetual(f): continue
        if f.get("oid") is None:
            unknown=t if unknown is None else max(unknown,t)
            continue
        k=(f["coin"],str(f["oid"]))
        orders[k]=max(t,orders.get(k,t))
    return orders,unknown

def acquire(store,wallet,end,cfg,previous=None):
    start=end-90*DAY
    windows=cfg["windows"]
    cap=cfg.get("max_pages_per_window",6); total=cfg.get("max_pages_per_wallet",12)
    if any(type(x) is not int or x<1 for x in (cap,total)): raise ValueError("Invalid acquisition budget")
    if any(type(windows[str(d)]["max_orders"]) is not int or windows[str(d)]["max_orders"]<1 for d in DAYS) or not 0<=windows["90"]["min_orders"]<=windows["90"]["max_orders"]:
        raise ValueError("Invalid order thresholds")
    saved=store.load_order_progress(wallet)
    if saved.get("end",0)>end: raise ValueError("Cannot rewind compact order evidence")
    # Read only aggregated order identities from existing normalized fills.
    legacy,unknown=store.order_evidence(wallet,start,end)
    orders={(c,o):t for c,o,t in saved.get("orders",[]) if start<=t<=end}
    for k,t in legacy.items(): orders[k]=max(t,orders.get(k,t))
    old_unknown=saved.get("unknown")
    if old_unknown is not None and start<=old_unknown<=end:
        unknown=max(unknown,old_unknown) if unknown is not None else old_unknown
    full=store.load_prefilter_progress(wallet).get("covered",[])
    audit=(previous or {}).get("fill_audit",{})
    if previous and audit.get("sweep_finished") and not audit.get("retention_limit_possible"):
        full=full+[[previous["start"],previous["end"]]]
    clip=lambda xs:merge([[max(a,start),min(b,end)] for a,b in xs])
    full=clip(full); covered=clip(full+saved.get("covered",[]))
    buffered={}; buffered_coverage=[]; pages=received=0; completed=[]
    def counts():
        return {str(d):sum(t>=end-d*DAY for t in orders.values()) for d in DAYS}
    def over():
        c=counts()
        return next((d for d in DAYS if c[str(d)]>windows[str(d)]["max_orders"]),None)
    def save():
        store.save_order_progress(wallet,dict(version=3,end=end,orders=[[c,o,t] for (c,o),t in sorted(orders.items())],unknown=unknown,covered=covered))
    def result(status,reason):
        return dict(status=status,reason=reason,counts=counts(),pages=pages,network_fills=received,
            windows_completed=completed,sweep_finished=len(completed)==len(DAYS),
            coverage_verified=False,covered_intervals=covered,checkpoint_resumed=bool(saved),
            fills=[],storage_mode="orders_only")
    d=over()
    if d is not None:
        save()
        return result("EXCLUDED","max_orders_"+str(d))
    upper=end
    for d in DAYS:
        lower=end-d*DAY; used=0
        for lo,hi in list(gaps(lower,upper,covered)):
            cursor=lo
            while cursor<=hi:
                if used>=cap or pages>=total: return result("INDETERMINATE","page_budget_"+str(d))
                page=core.free_request(store,{"type":"userFillsByTime","user":wallet,"startTime":cursor,"endTime":hi,"aggregateByTime":False},True)
                if not isinstance(page,list) or any(not cursor<=int(f["time"])<=hi for f in page): raise ValueError("Unexpected fills response")
                pages+=1; used+=1; received+=len(page)
                evidence,missing=order_index(page,end)
                for k,t in evidence.items(): orders[k]=max(t,orders.get(k,t))
                if missing is not None: unknown=max(unknown,missing) if unknown is not None else missing
                saturated=len(page)>=2000
                latest=max((int(f["time"]) for f in page),default=cursor)
                interval=[cursor,latest-1 if saturated else hi]
                covered=merge(covered+[interval]); buffered_coverage=merge(buffered_coverage+[interval])
                for f in page: buffered[(f["coin"],str(f["tid"]))]=f
                save()
                excess=over()
                if excess is not None: return result("EXCLUDED","max_orders_"+str(excess))
                if not saturated: break
                if latest<=cursor: return result("INDETERMINATE","pagination_boundary_"+str(d))
                cursor=latest
        completed.append(d); upper=lower-1
    if counts()["90"]<windows["90"]["min_orders"]: return result("INDETERMINATE","minimum_not_verified")
    if unknown is not None: return result("INDETERMINATE","missing_order_ids")
    save()
    # Admission is provisional. Promote only actual full payloads, with separate
    # coverage; an order-only checkpoint never certifies detailed fill coverage.
    full=merge(full+buffered_coverage)
    if buffered or buffered_coverage:
        store.save_prefilter_page(wallet,list(buffered.values()),{"version":2,"covered":full})
    hydration_pages=0
    for lo,hi in list(gaps(start,end,full)):
        cursor=lo
        while cursor<=hi:
            if hydration_pages>=total:
                r=result("INDETERMINATE","detail_page_budget"); r["detail_pages"]=hydration_pages; return r
            page=core.free_request(store,{"type":"userFillsByTime","user":wallet,"startTime":cursor,"endTime":hi,"aggregateByTime":False},True)
            if not isinstance(page,list) or any(not cursor<=int(f["time"])<=hi for f in page): raise ValueError("Unexpected detail response")
            hydration_pages+=1
            evidence,missing=order_index(page,end)
            for k,t in evidence.items(): orders[k]=max(t,orders.get(k,t))
            if missing is not None: unknown=max(unknown,missing) if unknown is not None else missing
            saturated=len(page)>=2000
            latest=max((int(f["time"]) for f in page),default=cursor)
            full=merge(full+[[cursor,latest-1 if saturated else hi]])
            store.save_prefilter_page(wallet,page,{"version":2,"covered":full})
            save()
            excess=over()
            if excess is not None:
                r=result("EXCLUDED","max_orders_"+str(excess)); r["detail_pages"]=hydration_pages; return r
            if unknown is not None: return result("INDETERMINATE","missing_order_ids")
            if not saturated: break
            if latest<=cursor: return result("INDETERMINATE","detail_pagination_boundary")
            cursor=latest
    # An API may omit older executions even after a completed traversal. Do not
    # publish detailed analytics if known compact evidence cannot be recovered.
    raw=store._fills(wallet,start,end)
    reconstructed,missing=order_index(raw,end)
    if missing is not None or any(reconstructed.get(k,-1)<t for k,t in orders.items()):
        r=result("INDETERMINATE","detail_evidence_not_recovered")
        r["detail_pages"]=hydration_pages
        return r
    r=result("COMPATIBLE","observed_limits")
    r.update(fills=raw,detail_pages=hydration_pages,storage_mode="full",
             detail_covered_intervals=full)
    return r
