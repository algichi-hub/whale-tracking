"""Pinned multipage ledger replay. New paid pages require a separately approved client.
The ledger is the durable journal; no TTL, checkpoint mutation or automatic retries.
"""
from .hyperdash_client import request_spec,BudgetError,Incomplete
from .four_contracts import receipt

def continuation(payload):
    if isinstance(payload,list):return None
    if not isinstance(payload,dict):raise Incomplete("Invalid page")
    meta=payload.get("meta") or {}
    if not isinstance(meta,dict):raise Incomplete("Invalid metadata")
    if meta.get("sample") or payload.get("truncated") or meta.get("truncated"):raise Incomplete("Sample or truncated page")
    nested=payload.get("data") if isinstance(payload.get("data"),dict) else {}
    cursors=[x for x in (payload.get("next_cursor"),meta.get("next_cursor"),nested.get("next_cursor")) if x is not None]
    if any(not isinstance(x,str) or not x for x in cursors) or len(set(cursors))>1:raise Incomplete("Invalid cursor")
    cursor=cursors[0] if cursors else None
    if (payload.get("has_more") or meta.get("has_more") or nested.get("has_more")) and not cursor:raise Incomplete("Continuation missing")
    if cursor and (payload.get("has_more") is False or meta.get("has_more") is False):raise Incomplete("Contradictory continuation")
    return cursor

def replay(store,endpoint,wallet,params,*,client=None,estimate=None,max_new=0,max_total=10000):
    """Yield (payload, receipt id); callers must persist idempotently before next().
    Replaying the same immutable initial query walks the same cursor chain.
    Cursor replaces time range; retain other filters. A missing page is never fetched by default.
    """
    if type(max_new) is not int or max_new<0 or type(max_total) is not int or max_total<1:raise ValueError("Invalid page bounds")
    initial=dict(params)
    if "cursor" in initial:raise ValueError("Initial range required")
    if endpoint not in ("equity_history","completed_trades","l1_actions"):raise ValueError("Unverified pagination contract")
    query=initial.copy();seen=set();new=0
    for _ in range(max_total):
        _,h=request_spec(endpoint,wallet,query)
        if h in seen:raise Incomplete("Repeated cursor")
        seen.add(h)
        row=receipt(store,endpoint,h)
        if row is None:
            if client is None or new>=max_new:raise Incomplete("Next page missing; resume with pinned initial query")
            if not client.approved or client.halted:raise BudgetError("New page not authorized")
            client.page(endpoint,wallet,query,estimate=estimate)
            new+=1
            if client.halted:raise BudgetError("Ambiguous page charge")
            row=receipt(store,endpoint,h)
            if row is None:raise BudgetError("Missing durable receipt")
        cursor=continuation(row[2])
        yield row[2],row[0]
        if cursor is None:return
        query={k:v for k,v in initial.items() if k not in ("start_time","end_time")}
        query["cursor"]=cursor
    raise Incomplete("Total page safety bound reached")
